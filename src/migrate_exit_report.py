#!/usr/bin/env python3
"""Render the migrate exit-tail study artifacts into a report.

Reads the per-day JSON artifacts written by ``migrate_exit_study.py`` and
prints a markdown comparison of the baseline (fixed 60 s horizon) against each
absolute stop variant, plus the per-day consistency of the best candidates.

This is report-only. It does not gate, trade or change any sample.

Usage::

    env PYTHONPATH=src .venv/bin/python src/migrate_exit_report.py \
        --artifacts output/backtest/migrate_exit_study/day_*.json
"""

from __future__ import annotations

import argparse
import json
import statistics
from pathlib import Path
from typing import Any


def _load(paths: list[Path]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    config: dict[str, Any] | None = None
    records: list[dict[str, Any]] = []
    for path in sorted(paths):
        payload = json.loads(path.read_text())
        if config is None:
            config = payload["config"]
        else:
            if payload["config"]["stops_pct"] != config["stops_pct"]:
                raise SystemExit(f"{path}: stop grid differs from the first day")
        records.extend(payload["records"])
    if config is None:
        raise SystemExit("no artifacts")
    return config, records


def _stats(
    records: list[dict[str, Any]],
    *,
    key: str,
    fee: float,
    notional_sol: float,
) -> dict[str, Any]:
    returns: list[float] = []
    pnls: list[float] = []
    fired = 0
    for record in records:
        entry = record["entry_px"]
        if key == "baseline":
            exit_px = record["baseline_px"]
        elif key.startswith("h"):
            exit_px = record["horizon_px"][key[1:]]
        else:
            stop_key = key[4:] if key.startswith("stop") else key
            exit_px = record["stop_px"][stop_key]
            hits = record.get("stop_hit")
            hit = hits.get(stop_key) if hits is not None else None
            if hit is None:
                # Artifacts written before stop_hit existed: a stop that
                # changed the exit price must have fired.
                hit = exit_px != record["baseline_px"]
            if hit:
                fired += 1
        raw = min(exit_px / entry - 1.0, 9.99)
        net = (1.0 + raw) * (1.0 - fee) / (1.0 + fee) - 1.0
        returns.append(raw)
        pnls.append(notional_sol * net)
    wins = sum(1 for value in pnls if value > 0)
    gains = sum(value for value in pnls if value > 0)
    losses = -sum(value for value in pnls if value < 0)
    ordered = sorted(returns)
    return {
        "n": len(records),
        "fired": fired,
        "win_rate": wins / len(records) if records else None,
        "median_return": statistics.median(returns) if returns else None,
        "mean_return": statistics.mean(returns) if returns else None,
        "profit_factor": gains / losses if losses else None,
        "catastrophic": (
            sum(1 for value in returns if value <= -0.99) / len(returns)
            if returns
            else None
        ),
        "tail_40": (
            sum(1 for value in returns if value <= -0.40) / len(returns)
            if returns
            else None
        ),
        "p10_return": ordered[int(0.10 * len(ordered))] if ordered else None,
        "pnl_sol": sum(pnls) if pnls else 0.0,
        "worst": min(returns) if returns else None,
        "best": max(returns) if returns else None,
    }


def _fmt(value: float | None, digits: int = 2, pct: bool = False) -> str:
    if value is None:
        return "—"
    if pct:
        return f"{value * 100:+.{digits}f} %"
    return f"{value:+.{digits}f}"


def render(config: dict[str, Any], records: list[dict[str, Any]]) -> str:
    fee = config["fee"]
    notional = config["notional_sol"]
    keys = (
        ["baseline"]
        + [f"h{horizon:g}" for horizon in config.get("horizons_s", [])]
        + [f"stop{stop:g}" for stop in config["stops_pct"]]
    )
    lines: list[str] = []
    lines.append("# Migrate exit-tail study (report-only)\n")
    if config.get("entry_rule") == "first":
        entry = (
            f"first buy print within {config['entry_window_ms']} ms "
            "(any notional, the original study's timing)"
        )
    else:
        entry = (
            f"first buy within {config['entry_window_ms']} ms with notional "
            f">= {config['min_notional_sol']} SOL (the deployed lane's timing)"
        )
    lines.append(
        f"Entry: WSOL migrate, `quoteInPool >= {config['min_liquidity_sol']:g}`, "
        f"{entry}, 60 s baseline horizon, "
        f"{fee * 100:g} %/side, {notional} SOL size.\n"
    )
    days = sorted({_day_of(record) for record in records})
    lines.append(f"Days: {', '.join(days)} — {len(records)} trades.\n")

    lines.append("## Combined\n")
    lines.append(
        "| policy | stop fired | n | win | median | mean | PF | cat | tail40 | PnL SOL |"
    )
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for key in keys:
        s = _stats(records, key=key, fee=fee, notional_sol=notional)
        lines.append(
            f"| {key} | {s['fired'] / s['n'] * 100:.1f} % | {s['n']} | "
            f"{s['win_rate'] * 100:.1f} % | {_fmt(s['median_return'], pct=True)} | "
            f"{_fmt(s['mean_return'], pct=True)} | {s['profit_factor']:.2f} | "
            f"{s['catastrophic'] * 100:.1f} % | {s['tail_40'] * 100:.1f} % | "
            f"{s['pnl_sol']:+.4f} |"
        )

    lines.append("\n## Per-day PnL\n")
    header = "| policy | " + " | ".join(days) + " | days positive |"
    lines.append(header)
    lines.append("| --- | " + " | ".join("---:" for _ in days) + " | --- |")
    by_day: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        day = _day_of(record)
        by_day.setdefault(day, []).append(record)
    for key in keys:
        cells: list[str] = []
        positive = 0
        for day in days:
            s = _stats(by_day.get(day, []), key=key, fee=fee, notional_sol=notional)
            cells.append(f"{s['pnl_sol']:+.3f}")
            if s["pnl_sol"] > 0:
                positive += 1
        lines.append(f"| {key} | " + " | ".join(cells) + f" | {positive}/{len(days)} |")

    lines.append("\n## Worst trade per policy\n")
    lines.append("| policy | worst | best |")
    lines.append("| --- | ---: | ---: |")
    for key in keys:
        s = _stats(records, key=key, fee=fee, notional_sol=notional)
        lines.append(f"| {key} | {_fmt(s['worst'], pct=True)} | {_fmt(s['best'], pct=True)} |")

    return "\n".join(lines) + "\n"


def _day_of(record: dict[str, Any]) -> str:
    # Full runs pass one day per artifact; keep the day on the record when the
    # scanner adds it, else fall back to UTC date from the trigger timestamp.
    if "day" in record:
        return record["day"]
    import datetime as dt

    return dt.datetime.fromtimestamp(
        record["trigger_ts"] / 1000, tz=dt.timezone.utc
    ).strftime("%Y-%m-%d")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", nargs="+", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config, records = _load(args.artifacts)
    report = render(config, records)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(report)
        print(f"wrote {args.output}")
    else:
        print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
