#!/usr/bin/env python3
"""Impact-vs-size curve from the pool reserves the lane already records.

Every paper entry and exit quote row carries a ``direct`` pump-amm snapshot
(``token_reserve``, ``quote_reserve``, ``fee_rate``). Those are enough to price
the *same* migration at any notional without placing an order and without a
second feed connection, so a sizing decision stops being a guess:

* entry impact at size ``S`` (constant-product buy into the entry snapshot);
* exit impact at size ``S`` (sell the tokens that buy returned, into the exit
  snapshot the lane recorded 30 s later -- usually the thinner side);
* the round trip ``proceeds / S - 1``: the tokens the buy returns are sold
  into the exit snapshot, so both AMM fees, both impacts and the price move
  between the two snapshots are inside it, and it is the route's realised
  return at that size;
* the size at which one-way impact reaches a target (the usable depth).

Read-only: it never writes to the run directory and never quotes anything.

    env PYTHONPATH=src .venv/bin/python src/capacity_curve.py \\
        --run-dir output/paper/stream_migrate_v8_directentry_20261213

The number to read is the **median**, not the mean: a handful of migrations
with very thin exit pools dominate the tail, and those are exactly the rows the
liquidity floor is meant to reject rather than the ones to size for.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path
from typing import Any, Iterable

from execution_simulator import direct_buy_quote, direct_sell_quote

REPO_ROOT = Path(__file__).resolve().parents[1]

DEFAULT_SIZES: tuple[float, ...] = (0.05, 0.1, 0.2, 0.4, 0.8, 1.6, 3.2)
DEFAULT_TARGET_PCT = 1.0


def load_jsonl(path: Path) -> list[dict[str, Any]]:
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
            if isinstance(row, dict):
                rows.append(row)
    return rows


def _snapshot(row: dict[str, Any]) -> dict[str, Any] | None:
    direct = row.get("direct")
    if not isinstance(direct, dict) or not direct.get("ok"):
        return None
    try:
        if (
            float(direct["token_reserve"]) <= 0
            or float(direct["quote_reserve"]) <= 0
        ):
            return None
        float(direct["fee_rate"])
    except (KeyError, TypeError, ValueError):
        return None
    return direct


def paired_snapshots(
    run_dir: Path,
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Entry/exit direct snapshots of the same trade, keyed by (mint, entry_ts)."""
    quotes = load_jsonl(run_dir / "quotes.jsonl")
    entries: dict[tuple[str, int], dict[str, Any]] = {}
    exits: dict[tuple[str, int], dict[str, Any]] = {}
    for row in quotes:
        try:
            key = (str(row["mint"]), int(row["entry_ts"]))
        except (KeyError, TypeError, ValueError):
            continue
        snapshot = _snapshot(row)
        if snapshot is None:
            continue
        if row.get("kind") == "entry":
            entries.setdefault(key, snapshot)
        elif row.get("kind") == "exit":
            exits.setdefault(key, snapshot)
    return [
        (entries[key], exits[key])
        for key in entries.keys() & exits.keys()
    ]


def entry_impact_pct(
    snapshot: dict[str, Any], size_sol: float
) -> tuple[float, float]:
    """Return ``(tokens_out, impact_pct)`` for a buy of ``size_sol``."""
    quote = direct_buy_quote(
        float(snapshot["token_reserve"]),
        float(snapshot["quote_reserve"]),
        float(snapshot["fee_rate"]),
        size_sol,
        1.0,
    )
    return float(quote["token_out"]), float(quote["price_impact_bps"]) / 100.0


def exit_impact_pct(
    snapshot: dict[str, Any], tokens_in: float
) -> tuple[float, float]:
    """Return ``(proceeds_sol, impact_pct)`` for selling ``tokens_in``."""
    quote = direct_sell_quote(
        float(snapshot["token_reserve"]),
        float(snapshot["quote_reserve"]),
        float(snapshot["fee_rate"]),
        tokens_in,
        1.0,
    )
    return float(quote["quote_net_sol"]), float(quote["price_impact_bps"]) / 100.0


def curve_row(
    entry: dict[str, Any], exit_snapshot: dict[str, Any], size_sol: float
) -> dict[str, float] | None:
    """One size, one trade: both impacts and the round-trip proceeds."""
    try:
        tokens, entry_impact = entry_impact_pct(entry, size_sol)
        proceeds, exit_impact = exit_impact_pct(exit_snapshot, tokens)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    return {
        "size_sol": size_sol,
        "entry_impact_pct": entry_impact,
        "exit_impact_pct": exit_impact,
        "round_trip_return": proceeds / size_sol - 1.0,
    }


def capacity_sol(
    snapshot: dict[str, Any], target_pct: float, *, side: str = "entry"
) -> float | None:
    """Largest size whose one-way impact stays at or below ``target_pct``.

    Bisection on the recorded reserves; ``None`` when even the smallest probe
    exceeds the target (or the snapshot is unusable). Entry capacity is the buy
    side; ``side="exit"`` is not meaningful here because the sell size follows
    from the buy size, so callers pass the entry snapshot.
    """
    if side != "entry":
        raise ValueError("capacity_sol prices the entry side only")
    lo, hi = 0.0, 0.01
    try:
        _, first = entry_impact_pct(snapshot, hi)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    if first > target_pct:
        return 0.0
    while True:
        hi *= 2.0
        try:
            _, impact = entry_impact_pct(snapshot, hi)
        except (TypeError, ValueError, ZeroDivisionError):
            return lo
        if impact > target_pct:
            break
        lo = hi
        if hi > 10_000.0:
            return hi
    for _ in range(60):
        mid = (lo + hi) / 2.0
        _, impact = entry_impact_pct(snapshot, mid)
        if impact > target_pct:
            hi = mid
        else:
            lo = mid
    return lo


def pct(values: Iterable[float], q: float) -> float | None:
    ordered = sorted(values)
    if not ordered:
        return None
    index = min(len(ordered) - 1, max(0, int(q * (len(ordered) - 1))))
    return ordered[index]


def build_report(
    run_dir: Path,
    sizes: Iterable[float] = DEFAULT_SIZES,
    target_pct: float = DEFAULT_TARGET_PCT,
) -> dict[str, Any]:
    pairs = paired_snapshots(run_dir)
    report: dict[str, Any] = {
        "run_dir": str(run_dir),
        "paired_trades": len(pairs),
        "target_impact_pct": target_pct,
        "sizes": [],
    }
    if not pairs:
        return report
    for size in sizes:
        rows = [row for entry, exit_snapshot in pairs if (
            row := curve_row(entry, exit_snapshot, size)
        )]
        if not rows:
            continue
        entry_impacts = [row["entry_impact_pct"] for row in rows]
        exit_impacts = [row["exit_impact_pct"] for row in rows]
        returns = [row["round_trip_return"] for row in rows]
        report["sizes"].append(
            {
                "size_sol": size,
                "n": len(rows),
                "entry_impact_median_pct": statistics.median(entry_impacts),
                "entry_impact_p90_pct": pct(entry_impacts, 0.9),
                "exit_impact_median_pct": statistics.median(exit_impacts),
                "exit_impact_p90_pct": pct(exit_impacts, 0.9),
                "round_trip_return_median_pct": (
                    statistics.median(returns) * 100.0
                ),
                "round_trip_return_mean_pct": (
                    statistics.fmean(returns) * 100.0
                ),
                "share_over_target_pct": (
                    100.0
                    * sum(
                        1
                        for value in entry_impacts
                        if value > target_pct
                    )
                    / len(entry_impacts)
                ),
            }
        )
    capacities = [
        value
        for entry, _ in pairs
        if (value := capacity_sol(entry, target_pct)) is not None
    ]
    report["capacity"] = {
        "n": len(capacities),
        "median_sol": statistics.median(capacities) if capacities else None,
        "p10_sol": pct(capacities, 0.1),
        "share_below_0_2_sol": (
            sum(1 for value in capacities if value < 0.2) / len(capacities)
            if capacities
            else None
        ),
    }
    return report


def format_markdown(report: dict[str, Any]) -> str:
    lines = [
        f"# Capacity curve — `{Path(report['run_dir']).name}`",
        "",
        f"Paired entry/exit reserve snapshots: **{report['paired_trades']}**",
        "",
    ]
    if not report["sizes"]:
        lines.append("No paired direct snapshots; is this a paper run dir?")
        return "\n".join(lines) + "\n"
    lines += [
        "| size SOL | n | entry impact med | entry p90 | exit impact med "
        "| exit p90 | round trip med | round trip mean | over target |",
        "| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for row in report["sizes"]:
        lines.append(
            "| {size:g} | {n} | {e:.2f}% | {ep:.2f}% | {x:.2f}% | {xp:.2f}% "
            "| {r:+.2f}% | {rm:+.2f}% | {o:.0f}% |".format(
                size=row["size_sol"],
                n=row["n"],
                e=row["entry_impact_median_pct"],
                ep=row["entry_impact_p90_pct"],
                x=row["exit_impact_median_pct"],
                xp=row["exit_impact_p90_pct"],
                r=row["round_trip_return_median_pct"],
                rm=row["round_trip_return_mean_pct"],
                o=row["share_over_target_pct"],
            )
        )
    capacity = report["capacity"]
    if capacity["median_sol"] is not None:
        lines += [
            "",
            "Entry capacity at the target impact: median **{med:.2f} SOL**, "
            "p10 **{p10:.2f} SOL**; **{below:.0%}** of trades have less than "
            "0.2 SOL of depth.".format(
                med=capacity["median_sol"],
                p10=capacity["p10_sol"],
                below=capacity["share_below_0_2_sol"] or 0.0,
            ),
            "",
            "Round trip is `proceeds / size - 1` against the recorded reserves, "
            "so it includes both AMM fees, both impacts and the price move "
            "between the entry and exit snapshots: the route's realised return "
            "at that size.",
        ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument(
        "--sizes",
        default=",".join(str(size) for size in DEFAULT_SIZES),
        help="comma-separated notional sizes in SOL",
    )
    parser.add_argument(
        "--target-impact-pct",
        type=float,
        default=DEFAULT_TARGET_PCT,
        help="one-way impact the capacity column solves for",
    )
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--md", type=Path)
    args = parser.parse_args(argv)
    try:
        sizes = tuple(float(part) for part in args.sizes.split(",") if part)
    except ValueError:
        parser.error("--sizes must be comma-separated numbers")
    report = build_report(args.run_dir, sizes, args.target_impact_pct)
    markdown = format_markdown(report)
    if args.md is not None:
        args.md.parent.mkdir(parents=True, exist_ok=True)
        args.md.write_text(markdown, encoding="utf-8")
    if args.json:
        sys.stdout.write(json.dumps(report, indent=2) + "\n")
    else:
        sys.stdout.write(markdown)
    return 0 if report["paired_trades"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
