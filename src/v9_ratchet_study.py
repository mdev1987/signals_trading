#!/usr/bin/env python3
"""Replay the v8 entry rule with a trailing (ratchet) exit and measure it.

This is a **research harness**, not the lane. It reads raw PumpAPI archives
(``*.jsonl.zst``), applies the frozen v8 entry contract signal-only (migration
gate, 0.5 SOL first print, 150 ms deadline), and then asks what a *ratchet*
would have done: track the running peak mark, sell the whole position at the
first 250 ms boundary where the mark retreats from that peak by ``trail``, and
otherwise sell at the ``max_hold`` horizon.

Why it exists: the fresh forward sample shows every v8 exit is the 30 s
horizon, so a winner is always sold at the 30 s mark and a loser is always
carried the full 30 s. A single-parameter ratchet is the cheapest way to ask
whether protecting the peak helps, without changing a single entry.

Fidelity notes, all deliberate, identical to ``v9_stop_study``:

* No Jupiter quotes exist in the archive. Fills are the feed print, optionally
  marked with ``--entry-slippage-bps`` / ``--exit-slippage-bps``. Live v8 also
  quotes the entry, so the archive read is optimistic; use the 50 bps variant.
* The trail is evaluated on the same 250 ms cadence as the lane, using the
  first print at or after each boundary.
* A position without a print inside ``freshness_ms`` of the deadline is a
  write-off at -100 %, exactly like the lane.
* The screen is **in-sample**: every archive day was already used to develop
  the gate. It sizes an effect and rejects an idea; it is not evidence of edge.
  See ``docs/V9_RATCHET_PREREGISTRATION.md``.

Examples::

    python src/v9_ratchet_study.py \\
        --sources /mnt/HDD/PumpAPI_Replay_Zst/2026-11-21 \\
        --trails 0.10,0.15,0.20,0.25,0.35,0.50 \\
        --max-hold-s 60 --baseline-horizon-s 30 \\
        --entry-slippage-bps 50 --exit-slippage-bps 50 \\
        --out output/studies/v9_ratchet_2026-11-21_costed
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any, Sequence

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from stream_migrate_lane import (  # noqa: E402
    pick_exit_price,
    trade_return,
)
from v9_stop_study import (  # noqa: E402
    Open,
    StudyConfig,
    expand_sources,
    iter_events,
    replay,
)


def simulate_ratchet(
    *,
    entry_px: float,
    entry_ts: int,
    marks: Sequence[tuple[int, float]],
    max_hold_ms: int,
    tick_ms: int,
    freshness_ms: int,
    fee: float,
    notional_sol: float,
    trail_pct: float | None = None,
    entry_slippage_bps: float = 0.0,
    exit_slippage_bps: float = 0.0,
) -> dict[str, Any]:
    """Price one trade with a trailing exit.

    ``trail_pct`` is a fraction (0.25 = sell once the mark is 25 % below its
    running peak). ``None`` or ``>= 1`` disables the trail (pure horizon). The
    trail compares raw marks to the raw entry print, like the lane; slippage
    and fees are applied afterwards so costs never move the trigger.
    """
    if entry_px <= 0:
        raise ValueError("entry_px must be positive")
    deadline = entry_ts + max_hold_ms
    entry_eff = entry_px * (1.0 + entry_slippage_bps / 10_000.0)

    peak = entry_px
    exit_px: float | None = None
    exit_ts = deadline
    reason = "horizon"

    if trail_pct is not None and 0.0 < trail_pct < 1.0:
        next_eval = entry_ts + tick_ms
        for ts, px in marks:
            if ts > deadline:
                break
            if ts < next_eval:
                continue
            next_eval = ts + tick_ms
            if px > peak:
                peak = px
            if px <= peak * (1.0 - trail_pct):
                exit_px = px
                exit_ts = ts
                reason = "trail"
                break
    else:
        for ts, px in marks:
            if ts > deadline:
                break
            if px > peak:
                peak = px

    if exit_px is None:
        exit_px = pick_exit_price(marks, deadline, freshness_ms=freshness_ms)
        if exit_px is None:
            reason = "write_off"

    exit_eff = (
        exit_px * (1.0 - exit_slippage_bps / 10_000.0)
        if exit_px is not None
        else None
    )
    ret, pnl = trade_return(
        entry_eff, exit_eff, fee=fee, notional_sol=notional_sol
    )
    gross = exit_eff / entry_eff - 1.0 if exit_eff is not None else -1.0
    peak_ret = peak / entry_px - 1.0
    return {
        "exit_px": exit_px,
        "exit_ts": exit_ts,
        "exit_reason": reason,
        "holding_ms": max(0, exit_ts - entry_ts),
        "return_pct": ret,
        "gross_return": gross,
        "pnl_sol": pnl,
        "peak_return": peak_ret,
        "peak_give_back": peak_ret - gross,
    }


def summarize_ratchet(
    rows: Sequence[dict[str, Any]], fee: float
) -> dict[str, Any]:
    """Aggregate closed trades for one variant."""
    n = len(rows)
    if n == 0:
        return {"closed": 0, "pnl_sol": 0.0}
    pnls = [float(r["pnl_sol"]) for r in rows]
    rets = [float(r["return_pct"]) for r in rows]
    wins = sum(1 for p in pnls if p > 0)
    gains = sum(p for p in pnls if p > 0)
    losses = -sum(p for p in pnls if p < 0)
    ordered = sorted(rets)

    def quantile(q: float) -> float:
        return ordered[min(len(ordered) - 1, max(0, int(q * len(ordered))))]

    trail_exits = [r for r in rows if r["exit_reason"] == "trail"]
    return {
        "closed": n,
        "pnl_sol": round(sum(pnls), 6),
        "win_rate": round(wins / n, 4),
        "profit_factor": round(gains / losses, 4) if losses > 0 else None,
        "median_return": round(statistics.median(rets), 6),
        "p10_return": round(quantile(0.10), 6),
        "p90_return": round(quantile(0.90), 6),
        "tail40": round(sum(1 for r in rets if r <= -0.40) / n, 4),
        "crash60": round(sum(1 for r in rets if r <= -0.60) / n, 4),
        "trail_exits": len(trail_exits),
        "trail_winners": sum(
            1
            for r in trail_exits
            if float(r.get("baseline_pnl_sol") or 0.0) > 0
        ),
        "mean_peak_give_back": round(
            statistics.mean(float(r["peak_give_back"]) for r in rows), 6
        ),
        "delta_vs_baseline_sol": round(
            sum(pnls) - sum(float(r["baseline_pnl_sol"]) for r in rows), 6
        ),
        "fee": fee,
    }


def build_rows(
    entries: Sequence[Open],
    config: StudyConfig,
    trails: Sequence[float | None],
    *,
    baseline_horizon_ms: int,
    max_hold_ms: int,
) -> list[dict[str, Any]]:
    """One row per (entry, trail level), with the 30 s baseline attached."""
    rows: list[dict[str, Any]] = []
    for position in entries:
        marks = position.marks
        baseline = simulate_ratchet(
            entry_px=position.entry_px,
            entry_ts=position.entry_ts,
            marks=marks,
            max_hold_ms=baseline_horizon_ms,
            tick_ms=config.tick_ms,
            freshness_ms=config.freshness_ms,
            fee=config.fee,
            notional_sol=config.notional_sol,
            trail_pct=None,
            entry_slippage_bps=config.entry_slippage_bps,
            exit_slippage_bps=config.exit_slippage_bps,
        )
        for trail in trails:
            result = simulate_ratchet(
                entry_px=position.entry_px,
                entry_ts=position.entry_ts,
                marks=marks,
                max_hold_ms=max_hold_ms,
                tick_ms=config.tick_ms,
                freshness_ms=config.freshness_ms,
                fee=config.fee,
                notional_sol=config.notional_sol,
                trail_pct=trail,
                entry_slippage_bps=config.entry_slippage_bps,
                exit_slippage_bps=config.exit_slippage_bps,
            )
            rows.append(
                {
                    "mint": position.mint,
                    "trigger_ts": position.trigger_ts,
                    "entry_ts": position.entry_ts,
                    "entry_px": position.entry_px,
                    "liquidity_sol": position.liquidity_sol,
                    "pool": position.pool,
                    "mcap_sol": position.mcap_sol,
                    "delay_ms": position.delay_ms,
                    "first_print_sol": position.first_print_sol,
                    "marks_n": len(marks),
                    "trail_pct": trail,
                    **result,
                    "baseline_pnl_sol": baseline["pnl_sol"],
                    "baseline_return": baseline["return_pct"],
                }
            )
    return rows


def _fmt(value: Any, digits: int = 3) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--sources",
        nargs="+",
        required=True,
        help="archive day directories or .jsonl(.zst) files, in time order",
    )
    parser.add_argument(
        "--trails",
        default="0.10,0.15,0.20,0.25,0.35,0.50",
        help="comma-separated trail fractions; 0/off means horizon-only",
    )
    parser.add_argument("--out", type=Path, default=Path("output/studies/v9_ratchet"))
    parser.add_argument("--baseline-horizon-s", type=float, default=30.0)
    parser.add_argument("--max-hold-s", type=float, default=60.0)
    parser.add_argument("--min-liquidity-sol", type=float, default=30.0)
    parser.add_argument("--allowed-pools", default="pump-amm")
    parser.add_argument("--entry-deadline-ms", type=int, default=150)
    parser.add_argument("--min-first-print-sol", type=float, default=0.5)
    parser.add_argument("--tick-ms", type=int, default=250)
    parser.add_argument("--freshness-ms", type=int, default=60_000)
    parser.add_argument("--max-open", type=int, default=10)
    parser.add_argument("--notional-sol", type=float, default=0.1)
    parser.add_argument("--fee", type=float, default=0.0125)
    parser.add_argument("--entry-slippage-bps", type=float, default=0.0)
    parser.add_argument("--exit-slippage-bps", type=float, default=0.0)
    parser.add_argument("--max-events", type=int, default=0)
    args = parser.parse_args(argv)

    trails: list[float | None] = []
    for token in str(args.trails).split(","):
        token = token.strip()
        if not token:
            continue
        value = float(token)
        trails.append(None if value <= 0 else value)
    if None not in trails:
        trails.insert(0, None)

    max_hold_ms = int(args.max_hold_s * 1000)
    baseline_horizon_ms = int(args.baseline_horizon_s * 1000)

    # The replay collects marks out to the longest horizon we will price, so the
    # 30 s baseline and the ratchet read the same path.
    config = StudyConfig(
        min_liquidity_sol=args.min_liquidity_sol,
        allowed_pools=frozenset(
            item.strip()
            for item in str(args.allowed_pools).split(",")
            if item.strip()
        ),
        entry_deadline_ms=args.entry_deadline_ms,
        min_first_print_sol=args.min_first_print_sol,
        horizon_ms=max(max_hold_ms, baseline_horizon_ms),
        tick_ms=args.tick_ms,
        freshness_ms=args.freshness_ms,
        max_open=args.max_open,
        notional_sol=args.notional_sol,
        fee=args.fee,
        entry_slippage_bps=args.entry_slippage_bps,
        exit_slippage_bps=args.exit_slippage_bps,
    )

    files = expand_sources(args.sources)
    print(f"sources: {len(files)} file(s)")
    replayed = replay(iter_events(files), config, max_events=args.max_events)
    entries = replayed["entries"]
    print(
        f"events {replayed['events']} · entries {len(entries)} · "
        f"censored {replayed['censored']} · skips {replayed['skips']}"
    )

    rows = build_rows(
        entries,
        config,
        trails,
        baseline_horizon_ms=baseline_horizon_ms,
        max_hold_ms=max_hold_ms,
    )
    by_trail: dict[float | None, list[dict[str, Any]]] = {}
    for row in rows:
        by_trail.setdefault(row["trail_pct"], []).append(row)

    variants: list[dict[str, Any]] = []
    for trail in trails:
        variant_rows = by_trail.get(trail, [])
        variants.append(
            {
                "trail_pct": trail,
                "max_hold_ms": max_hold_ms,
                "stats": summarize_ratchet(variant_rows, config.fee),
            }
        )

    config_dict = asdict(config)
    config_dict["allowed_pools"] = sorted(config_dict["allowed_pools"])
    summary = {
        "kind": "v9_ratchet_study",
        "config": config_dict,
        "baseline_horizon_ms": baseline_horizon_ms,
        "max_hold_ms": max_hold_ms,
        "sources": [str(path) for path in files],
        "events": replayed["events"],
        "entries": len(entries),
        "censored": replayed["censored"],
        "skips": replayed["skips"],
        "variants": variants,
    }
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "summary.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
    with (args.out / "trades.jsonl").open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, default=str) + "\n")

    header = (
        f"{'trail':>6} {'n':>4} {'pnl':>9} {'PF':>6} {'win':>6} "
        f"{'med':>7} {'p10':>7} {'tail40':>7} {'crash60':>8} "
        f"{'trails':>7} {'clipW':>6} {'giveback':>9} {'delta':>9}"
    )
    print(header)
    for block in variants:
        stats = block["stats"]
        trail = block["trail_pct"]
        if not stats.get("closed"):
            label = "off" if trail is None else f"-{trail * 100:.0f}%"
            print(f"{label:>6} {'0':>4}")
            continue
        label = "off" if trail is None else f"-{trail * 100:.0f}%"
        print(
            f"{label:>6} {stats['closed']:>4} {stats['pnl_sol']:>9.4f} "
            f"{_fmt(stats['profit_factor']):>6} "
            f"{stats['win_rate'] * 100:>5.1f}% "
            f"{stats['median_return'] * 100:>6.1f}% "
            f"{stats['p10_return'] * 100:>6.1f}% "
            f"{stats['tail40'] * 100:>6.1f}% "
            f"{stats['crash60'] * 100:>7.1f}% "
            f"{stats['trail_exits']:>7} "
            f"{stats['trail_winners']:>6} "
            f"{stats['mean_peak_give_back'] * 100:>8.1f}% "
            f"{stats['delta_vs_baseline_sol']:>9.4f}"
        )
    print(f"wrote {args.out / 'summary.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
