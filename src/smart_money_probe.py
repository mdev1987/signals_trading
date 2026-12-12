#!/usr/bin/env python3
"""Probe the wallet behind the migration first print, before any CabalSpy spend.

This is a **research probe**, not the lane. It replays the frozen v8 entry rule
over a PumpAPI archive with the v9 replay, then answers three key-free
feasibility questions for a smart-money entry variant:

1. How concentrated are the wallets that sign the first qualifying BUY print?
   If a handful of wallets recur, a CabalSpy label on ~50 wallets covers most
   entries; if every print is a fresh wallet, the pipeline is expensive.
2. Do repeat first-print wallets trade differently from one-off wallets?
3. What is the 30 s horizon mark for each entry, so the signer can be joined to
   the outcome once labelled.

It spends **zero** CabalSpy credits. It only measures. See
``docs/SMART_MONEY_ENTRY_FEASIBILITY.md``.

Examples::

    python src/smart_money_probe.py \\
        --sources /mnt/HDD/PumpAPI_Replay_Zst/2026-11-21 \\
        --entry-slippage-bps 50 --exit-slippage-bps 50 \\
        --out output/studies/smart_money_probe_2026-11-21
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Sequence

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from v9_stop_study import (  # noqa: E402
    StudyConfig,
    expand_sources,
    iter_events,
    replay,
    simulate_exit,
)


def build_rows(entries, config: StudyConfig) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for position in entries:
        result = simulate_exit(
            entry_px=position.entry_px,
            entry_ts=position.entry_ts,
            marks=position.marks,
            horizon_ms=config.horizon_ms,
            tick_ms=config.tick_ms,
            freshness_ms=config.freshness_ms,
            fee=config.fee,
            notional_sol=config.notional_sol,
            stop_pct=None,
            entry_slippage_bps=config.entry_slippage_bps,
            exit_slippage_bps=config.exit_slippage_bps,
        )
        rows.append(
            {
                "mint": position.mint,
                "entry_ts": position.entry_ts,
                "first_print_signer": position.first_print_signer,
                "first_print_sol": position.first_print_sol,
                "delay_ms": position.delay_ms,
                "liquidity_sol": position.liquidity_sol,
                "marks_n": len(position.marks),
                **result,
            }
        )
    return rows


def summarize(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    signers = [r["first_print_signer"] for r in rows]
    present = [s for s in signers if s]
    counts = Counter(present)
    unique = len(counts)
    repeat_wallets = {w for w, c in counts.items() if c >= 2}
    repeat_rows = [r for r in rows if r["first_print_signer"] in repeat_wallets]
    oneoff_rows = [
        r
        for r in rows
        if r["first_print_signer"] and r["first_print_signer"] not in repeat_wallets
    ]

    def mean_ret(rs):
        return (
            round(statistics.mean(r["return_pct"] for r in rs), 6) if rs else None
        )

    # Gini-free concentration: share of entries covered by the top-k wallets.
    top = counts.most_common()
    total_present = len(present)
    coverage: dict[str, float] = {}
    for k in (1, 5, 10, 25, 50):
        covered = sum(c for _, c in top[:k])
        coverage[str(k)] = round(covered / total_present, 4) if total_present else 0.0

    return {
        "entries": n,
        "with_signer": total_present,
        "unique_signers": unique,
        "top_wallet": (top[0] if top else None),
        "top_wallet_share": round(top[0][1] / total_present, 4) if top else None,
        "repeat_wallet_count": len(repeat_wallets),
        "repeat_wallet_entries": len(repeat_rows),
        "repeat_wallet_mean_return": mean_ret(repeat_rows),
        "oneoff_wallet_entries": len(oneoff_rows),
        "oneoff_wallet_mean_return": mean_ret(oneoff_rows),
        "top_k_coverage": coverage,
        "top_wallets": [
            {"wallet": w, "entries": c, "mean_return": mean_ret(
                [r for r in rows if r["first_print_signer"] == w]
            )}
            for w, c in top[:15]
        ],
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", nargs="+", required=True)
    parser.add_argument("--out", type=Path, default=Path("output/studies/smart_money_probe"))
    parser.add_argument("--min-liquidity-sol", type=float, default=30.0)
    parser.add_argument("--allowed-pools", default="pump-amm")
    parser.add_argument("--entry-deadline-ms", type=int, default=150)
    parser.add_argument("--min-first-print-sol", type=float, default=0.5)
    parser.add_argument("--horizon-s", type=float, default=30.0)
    parser.add_argument("--tick-ms", type=int, default=250)
    parser.add_argument("--freshness-ms", type=int, default=60_000)
    parser.add_argument("--max-open", type=int, default=10)
    parser.add_argument("--notional-sol", type=float, default=0.1)
    parser.add_argument("--fee", type=float, default=0.0125)
    parser.add_argument("--entry-slippage-bps", type=float, default=0.0)
    parser.add_argument("--exit-slippage-bps", type=float, default=0.0)
    args = parser.parse_args(argv)

    config = StudyConfig(
        min_liquidity_sol=args.min_liquidity_sol,
        allowed_pools=frozenset(
            i.strip() for i in str(args.allowed_pools).split(",") if i.strip()
        ),
        entry_deadline_ms=args.entry_deadline_ms,
        min_first_print_sol=args.min_first_print_sol,
        horizon_ms=int(args.horizon_s * 1000),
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
    replayed = replay(iter_events(files), config)
    entries = replayed["entries"]
    print(
        f"events {replayed['events']} · entries {len(entries)} · "
        f"censored {replayed['censored']}"
    )

    rows = build_rows(entries, config)
    stats = summarize(rows)
    summary = {
        "kind": "smart_money_probe",
        "sources": [str(p) for p in files],
        "entries": len(entries),
        "cost": {
            "fee": config.fee,
            "entry_slippage_bps": config.entry_slippage_bps,
            "exit_slippage_bps": config.exit_slippage_bps,
        },
        "signers": stats,
    }
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "summary.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
    with (args.out / "entries.jsonl").open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, default=str) + "\n")

    print(
        f"entries {stats['entries']} · with signer {stats['with_signer']} · "
        f"unique signers {stats['unique_signers']} · "
        f"top wallet share {stats['top_wallet_share']}"
    )
    print(f"top-k coverage: {stats['top_k_coverage']}")
    print(
        f"repeat-wallet entries {stats['repeat_wallet_entries']} "
        f"mean {stats['repeat_wallet_mean_return']} vs "
        f"one-off {stats['oneoff_wallet_entries']} "
        f"mean {stats['oneoff_wallet_mean_return']}"
    )
    print(f"wrote {args.out / 'summary.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())