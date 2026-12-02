"""Descriptive report for the Debot token snapshots gathered at scanner entries.

Reads the append-only ``snapshots.jsonl`` written by :mod:`debot_snapshot` and
joins it to a paper run dir by mint. It answers three questions, all
descriptive:

1. **Coverage.** How many entries have a point-in-time snapshot at all? A
   snapshot taken after the entry is labelled ``pit: false`` and excluded from
   every feature comparison.
2. **Lag.** How fresh was the snapshot (``lag_ms``) and how stale was Debot's
   own market row (``api_age_ms``)?
3. **Features.** For closed trades that have a PIT snapshot, compare the
   median of each Debot field between catastrophic outcomes
   (``return_pct <= -0.90``) and the rest.

This is not a gate, not a filter, and not a pre-registered result. With a
handful of PIT entries it reports counts and medians plus an explicit
"insufficient" marker; it never tunes a threshold and never writes to a
strategy database. A finding here is a candidate for a separate
pre-registration on a fresh sample, nothing more.

Usage::

    env PYTHONPATH=src .venv/bin/python src/debot_snapshot_report.py \\
        --run-dir output/paper/live_YYYYMMDD_HHMMSS \\
        --snapshots output/debot/snapshots.jsonl \\
        --md /tmp/opencode/debot_report.md \\
        --json /tmp/opencode/debot_report.json
"""

from __future__ import annotations

import argparse
import json
import statistics
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from debot_snapshot import HEATMAP_FILE, RANK_FILE, SNAPSHOTS_FILE

CATASTROPHIC_RETURN = -0.90
MIN_GROUP = 10

NUMERIC_FEATURES = (
    "liquidity",
    "total_liquidity",
    "holders",
    "mkt_cap",
    "volume_1h",
    "volume_24h",
    "buys_1h",
    "sells_1h",
    "buy_wallets_1h",
    "sell_wallets_1h",
    "percent_5m",
    "percent_1h",
    "percent_24h",
    "top10_position",
    "pool_count",
    "top_pool_liquidity",
)

BOOLEAN_FEATURES = (
    "is_launched",
    "dev_position_clear",
    "has_twitter",
)


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    records: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict):
                records.append(record)
    return records


def percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def median(values: list[float]) -> float | None:
    return statistics.median(values) if values else None


def _iso(ms: int | None) -> str | None:
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000.0, UTC).isoformat()


def load_entries(run_dir: Path) -> list[dict[str, Any]]:
    """Unique mints in first-seen order, with the earliest entry timestamp."""
    entries = load_jsonl(run_dir / "entries.jsonl")
    unique: dict[str, dict[str, Any]] = {}
    for entry in entries:
        mint = entry.get("mint")
        if not isinstance(mint, str) or not mint:
            continue
        if mint not in unique:
            unique[mint] = {
                "mint": mint,
                "entry_ts_ms": entry.get("entry_ts_ms"),
                "signal_ts_ms": entry.get("signal_ts_ms"),
            }
    return list(unique.values())


def load_closed_trades(run_dir: Path) -> dict[str, dict[str, Any]]:
    """Last closed trade per mint."""
    closed: dict[str, dict[str, Any]] = {}
    for trade in load_jsonl(run_dir / "trades.jsonl"):
        mint = trade.get("mint")
        if not isinstance(mint, str) or trade.get("pnl_sol") is None:
            continue
        closed[mint] = trade
    return closed


def pick_snapshot_per_mint(
    snapshots: list[dict[str, Any]], *, pit_only: bool
) -> dict[str, dict[str, Any]]:
    chosen: dict[str, dict[str, Any]] = {}
    for record in snapshots:
        if record.get("record_type") != "snapshot":
            continue
        mint = record.get("mint")
        if not isinstance(mint, str) or not mint:
            continue
        if pit_only and record.get("pit") is not True:
            continue
        previous = chosen.get(mint)
        if previous is None:
            chosen[mint] = record
            continue
        previous_lag = previous.get("lag_ms")
        current_lag = record.get("lag_ms")
        if current_lag is not None and (previous_lag is None or current_lag < previous_lag):
            chosen[mint] = record
    return chosen


def _values(rows: list[dict[str, Any]], feature: str) -> list[float]:
    values: list[float] = []
    for row in rows:
        value = row.get(feature)
        if isinstance(value, bool) or value is None:
            continue
        if isinstance(value, (int, float)):
            values.append(float(value))
    return values


def _shares(rows: list[dict[str, Any]], feature: str) -> dict[str, Any]:
    present = [row.get(feature) for row in rows if row.get(feature) is not None]
    truthy = sum(1 for value in present if value)
    return {
        "n": len(present),
        "true": truthy,
        "share": (truthy / len(present)) if present else None,
    }


def compare_features(
    rows: list[dict[str, Any]], catastrophic: list[dict[str, Any]]
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for feature in NUMERIC_FEATURES:
        cat_values = _values(catastrophic, feature)
        other_values = _values([row for row in rows if row not in catastrophic], feature)
        sufficient = len(cat_values) >= MIN_GROUP and len(other_values) >= MIN_GROUP
        result[feature] = {
            "sufficient": sufficient,
            "catastrophic": {"n": len(cat_values), "median": median(cat_values)},
            "other": {"n": len(other_values), "median": median(other_values)},
        }
    for feature in BOOLEAN_FEATURES:
        result[feature] = {
            "catastrophic": _shares(catastrophic, feature),
            "other": _shares(
                [row for row in rows if row not in catastrophic],
                feature,
            ),
        }
    return result


def feed_overlap(
    entry_mints: set[str], rank_records: list[dict[str, Any]], heatmap_records: list[dict[str, Any]]
) -> dict[str, Any]:
    latest_rank = next((record for record in reversed(rank_records) if record.get("rows")), None)
    latest_rank_mints = {
        row.get("mint") for row in (latest_rank or {}).get("rows") or [] if row.get("mint")
    }
    union_rank_mints: set[str] = set()
    for record in rank_records:
        for row in record.get("rows") or []:
            if row.get("mint"):
                union_rank_mints.add(row["mint"])
    heatmap_mints: set[str] = set()
    for record in heatmap_records:
        for token in record.get("tokens") or []:
            if token.get("mint"):
                heatmap_mints.add(token["mint"])
    return {
        "entry_mints": len(entry_mints),
        "rank_latest": {
            "captured_at": (latest_rank or {}).get("captured_at"),
            "universe": len(latest_rank_mints),
            "overlap": len(entry_mints & latest_rank_mints),
        },
        "rank_union": {"universe": len(union_rank_mints), "overlap": len(entry_mints & union_rank_mints)},
        "heatmap": {"universe": len(heatmap_mints), "overlap": len(entry_mints & heatmap_mints)},
    }


def build_report(
    run_dir: Path,
    snapshots_path: Path,
    *,
    rank_path: Path | None = None,
    heatmap_path: Path | None = None,
) -> dict[str, Any]:
    entries = load_entries(run_dir)
    entry_mints = {entry["mint"] for entry in entries}
    snapshots = load_jsonl(snapshots_path)
    trades = load_closed_trades(run_dir)
    pit = pick_snapshot_per_mint(snapshots, pit_only=True)
    any_snapshot = pick_snapshot_per_mint(snapshots, pit_only=False)

    pit_rows = []
    for mint, snapshot in pit.items():
        trade = trades.get(mint)
        if trade is None:
            continue
        row = dict(snapshot)
        row["return_pct"] = trade.get("return_pct")
        row["exit_reason"] = trade.get("exit_reason")
        pit_rows.append(row)

    catastrophic = [
        row
        for row in pit_rows
        if isinstance(row.get("return_pct"), (int, float))
        and row["return_pct"] <= CATASTROPHIC_RETURN
    ]
    lags = [
        float(record["lag_ms"])
        for record in pit.values()
        if isinstance(record.get("lag_ms"), (int, float))
    ]
    api_ages = [
        float(record["api_age_ms"])
        for record in pit.values()
        if isinstance(record.get("api_age_ms"), (int, float))
    ]
    pit_captures = [record.get("captured_at_ms") for record in pit.values()]
    pit_captures = [value for value in pit_captures if isinstance(value, int)]

    report: dict[str, Any] = {
        "generated_at": _iso(int(datetime.now(UTC).timestamp() * 1000)),
        "run_dir": str(run_dir),
        "snapshots_path": str(snapshots_path),
        "entries": {"total": len(entries), "unique_mints": len(entry_mints)},
        "snapshots": {
            "records": len(snapshots),
            "mints_any": len(any_snapshot),
            "mints_pit": len(pit),
            "pit_share": (len(pit) / len(entry_mints)) if entry_mints else None,
            "first_pit_capture": _iso(min(pit_captures)) if pit_captures else None,
            "last_pit_capture": _iso(max(pit_captures)) if pit_captures else None,
            "lag_ms": {
                "n": len(lags),
                "median": median(lags),
                "p90": percentile(lags, 0.90),
                "max": max(lags) if lags else None,
            },
            "api_age_ms": {
                "n": len(api_ages),
                "median": median(api_ages),
                "p90": percentile(api_ages, 0.90),
            },
        },
        "closed_trades": {
            "with_pit_snapshot": len(pit_rows),
            "catastrophic": len(catastrophic),
            "catastrophic_share": (len(catastrophic) / len(pit_rows)) if pit_rows else None,
        },
        "features": compare_features(pit_rows, catastrophic),
        "feeds": feed_overlap(
            entry_mints,
            load_jsonl(rank_path or (snapshots_path.parent / RANK_FILE)),
            load_jsonl(heatmap_path or (snapshots_path.parent / HEATMAP_FILE)),
        ),
        "notes": [
            "Descriptive only: no gate, threshold or bot behaviour changes.",
            "Only pit=true snapshots are compared; late captures are excluded.",
            f"Numeric comparisons need >= {MIN_GROUP} per group; otherwise 'sufficient' is false.",
            "api_age_ms = captured_at_ms - Debot's update_time; a negative value means the "
            "provider's clock is ahead (observed -177 s), so read it as skew, not freshness.",
            "A signal here is a candidate for a new pre-registration, not a result.",
        ],
    }
    return report


def render_markdown(report: dict[str, Any]) -> str:
    snapshots = report["snapshots"]
    entries = report["entries"]
    closed = report["closed_trades"]
    feeds = report["feeds"]
    lines = [
        "# Debot snapshot report (descriptive)",
        "",
        f"Run dir: `{report['run_dir']}`  ",
        f"Generated: {report['generated_at']}",
        "",
        "## Coverage",
        "",
        "| item | value |",
        "| --- | ---: |",
        f"| unique entry mints | {entries['unique_mints']} |",
        f"| mints with any snapshot | {snapshots['mints_any']} |",
        f"| mints with PIT snapshot | {snapshots['mints_pit']} |",
        f"| PIT share | {_pct(snapshots['pit_share'])} |",
        f"| PIT lag median / p90 | {_ms(snapshots['lag_ms']['median'])} / {_ms(snapshots['lag_ms']['p90'])} |",
        f"| Debot row age median / p90 | {_ms(snapshots['api_age_ms']['median'])} / {_ms(snapshots['api_age_ms']['p90'])} |",
        f"| PIT window | {snapshots['first_pit_capture']} -> {snapshots['last_pit_capture']} |",
        "",
        "## Outcomes (PIT rows only)",
        "",
        f"Closed trades joined: **{closed['with_pit_snapshot']}**, "
        f"catastrophic (`<= -90 %`): **{closed['catastrophic']}** "
        f"({_pct(closed['catastrophic_share'])}).",
        "",
        "## Features (median)",
        "",
        "| feature | catastrophic (n) | other (n) | sufficient |",
        "| --- | ---: | ---: | :---: |",
    ]
    for feature in NUMERIC_FEATURES:
        row = report["features"][feature]
        lines.append(
            "| {feature} | {cat} ({cat_n}) | {other} ({other_n}) | {ok} |".format(
                feature=feature,
                cat=_num(row["catastrophic"]["median"]),
                cat_n=row["catastrophic"]["n"],
                other=_num(row["other"]["median"]),
                other_n=row["other"]["n"],
                ok="yes" if row["sufficient"] else "no",
            )
        )
    lines.extend(["", "| flag | catastrophic share | other share |", "| --- | ---: | ---: |"])
    for feature in BOOLEAN_FEATURES:
        row = report["features"][feature]
        lines.append(
            f"| {feature} | {_pct(row['catastrophic']['share'])} "
            f"({row['catastrophic']['n']}) | {_pct(row['other']['share'])} "
            f"({row['other']['n']}) |"
        )
    lines.extend(
        [
            "",
            "## Community feeds vs the scanner universe",
            "",
            "| feed | universe | overlap with entry mints |",
            "| --- | ---: | ---: |",
            f"| rank (latest capture) | {feeds['rank_latest']['universe']} | "
            f"{feeds['rank_latest']['overlap']} |",
            f"| rank (union of captures) | {feeds['rank_union']['universe']} | "
            f"{feeds['rank_union']['overlap']} |",
            f"| heatmap signal tokens | {feeds['heatmap']['universe']} | "
            f"{feeds['heatmap']['overlap']} |",
            "",
            "A zero overlap means the feed cannot be joined to the scanner's "
            "entries; it is inspection data, not a feature.",
            "",
            "## Notes",
            "",
        ]
    )
    lines.extend(f"- {note}" for note in report["notes"])
    lines.append("")
    return "\n".join(lines)


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.1f} %"


def _num(value: float | None) -> str:
    if value is None:
        return "n/a"
    if abs(value) >= 1000:
        return f"{value:,.0f}"
    return f"{value:.4g}"


def _ms(value: float | None) -> str:
    return "n/a" if value is None else f"{value / 1000:.1f} s"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Describe Debot snapshots against a paper run.")
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--snapshots", type=Path)
    parser.add_argument("--rank", type=Path)
    parser.add_argument("--heatmap", type=Path)
    parser.add_argument("--md", type=Path)
    parser.add_argument("--json", type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    snapshots_path = args.snapshots or (args.run_dir / SNAPSHOTS_FILE)
    report = build_report(
        args.run_dir,
        snapshots_path,
        rank_path=args.rank,
        heatmap_path=args.heatmap,
    )
    markdown = render_markdown(report)
    if args.md:
        args.md.parent.mkdir(parents=True, exist_ok=True)
        args.md.write_text(markdown, encoding="utf-8")
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(markdown)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
