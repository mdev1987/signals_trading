#!/usr/bin/env python3
"""Decompose a paper run's PnL under four execution-routing models.

This is a **report tool**, not the lane. It reads a run directory's
``trades.jsonl`` and ``quotes.jsonl`` and prices the same 48 (or N) trades under:

* **paper**     - what the lane recorded (print fills, 1.25 %/side);
* **direct**    - entry and exit at the recorded pump-amm reserve quotes;
* **aggregator**- entry and exit at the recorded Jupiter quote;
* **route**     - cheapest entry, then the best exit.

The point is to separate the *entry* lever from the *exit* lever, because the
fresh v8 sample says the entire difference is on entry.

Key caveat, stated in the report: an aggregator quote is **not a fill**. The lane
accepted entries ~20 % cheaper than the pump-amm pool; that is either a real
migration-arbitrage edge or a stale/illiquid route, and only a real (or
unsigned-simulated) fill can tell. This tool measures the quotes, not the fills.

Examples::

    python src/entry_route_gap.py --run-dir output/paper/stream_migrate_..._20261211
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path
from typing import Any, Sequence

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

RENT_PCT_PER_POSITION = 0.02039


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def match_entry_quote(
    trade: dict[str, Any], quotes: Sequence[dict[str, Any]]
) -> dict[str, Any] | None:
    """The entry quote the lane actually used: same mint and same out_amount."""
    mint = trade["mint"]
    used = trade.get("entry_out_amount")
    cands = [
        q
        for q in quotes
        if q.get("kind") == "entry" and q.get("mint") == mint and q.get("ok")
    ]
    exact = [q for q in cands if q.get("out_amount") == used]
    if exact:
        return exact[0]
    if not cands:
        return None
    return min(cands, key=lambda q: abs((q.get("out_amount") or 0) - (used or 0)))


def trade_return(entry_px: float | None, exit_px: float | None) -> float | None:
    if not entry_px or not exit_px or entry_px <= 0:
        return None
    return exit_px / entry_px - 1.0


def analyze(
    trades: Sequence[dict[str, Any]],
    quotes: Sequence[dict[str, Any]],
    *,
    notional_sol: float = 0.1,
) -> dict[str, Any]:
    exits = {
        q["mint"]: q
        for q in quotes
        if q.get("kind") == "exit" and q.get("ok")
    }
    rows: list[dict[str, Any]] = []
    for trade in trades:
        entry = match_entry_quote(trade, quotes)
        exit_q = exits.get(trade["mint"])
        if not entry or not exit_q:
            continue
        ae = entry.get("price_sol")
        de = (entry.get("direct") or {}).get("price_sol")
        ax = exit_q.get("price_sol")
        dx = (exit_q.get("direct") or {}).get("price_sol")
        rows.append(
            {
                "mint": trade["mint"],
                "paper_pnl_sol": float(trade.get("pnl_sol") or 0.0),
                "print_px": trade.get("entry_px"),
                "entry_agg_px": ae,
                "entry_direct_px": de,
                "exit_agg_px": ax,
                "exit_direct_px": dx,
                "entry_agg_over_print": (ae / trade["entry_px"])
                if ae and trade.get("entry_px")
                else None,
                "entry_direct_over_print": (de / trade["entry_px"])
                if de and trade.get("entry_px")
                else None,
                "ret_direct_direct": trade_return(de, dx),
                "ret_direct_agg": trade_return(de, ax),
                "ret_agg_direct": trade_return(ae, dx),
                "ret_agg_agg": trade_return(ae, ax),
            }
        )

    def total(key: str, *, pnl: bool = False) -> dict[str, Any]:
        if pnl:
            vals = [r["paper_pnl_sol"] for r in rows]
        else:
            vals = [r[key] * notional_sol for r in rows if r[key] is not None]
        return {
            "total_sol": round(sum(vals), 4),
            "mean_pct": round(100.0 * statistics.mean(vals) / notional_sol, 2)
            if vals
            else None,
            "n": len(vals),
        }

    gaps = [r["entry_agg_over_print"] for r in rows if r["entry_agg_over_print"]]
    direct_anomalies = [
        r for r in rows if (r["entry_direct_over_print"] or 0) > 1.5
    ]
    return {
        "n": len(rows),
        "models": {
            "paper": total("", pnl=True),
            "direct_direct": total("ret_direct_direct"),
            "direct_agg": total("ret_direct_agg"),
            "agg_direct": total("ret_agg_direct"),
            "agg_agg": total("ret_agg_agg"),
        },
        "entry_gap": {
            "agg_over_print_median": round(statistics.median(gaps), 3) if gaps else None,
            "agg_over_print_mean": round(statistics.mean(gaps), 3) if gaps else None,
            "cheaper_than_print_10pct": sum(1 for g in gaps if g < 0.90),
            "n": len(gaps),
        },
        "direct_quote_anomalies_over_1_5x_print": [
            {"mint": r["mint"], "ratio": round(r["entry_direct_over_print"], 3)}
            for r in direct_anomalies
        ],
        "rent_sol_if_locked": round(RENT_PCT_PER_POSITION * notional_sol * len(rows), 4),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--notional-sol", type=float, default=0.1)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    trades = load_jsonl(args.run_dir / "trades.jsonl")
    quotes = load_jsonl(args.run_dir / "quotes.jsonl")
    result = analyze(trades, quotes, notional_sol=args.notional_sol)

    if args.json:
        print(json.dumps(result, indent=2))
        return 0

    print(f"run {args.run_dir}  trades {result['n']}")
    print(f"{'model':22s} {'total SOL':>10} {'mean/trade':>11}")
    labels = {
        "paper": "paper (print fills)",
        "direct_direct": "direct / direct",
        "direct_agg": "direct / aggregator",
        "agg_direct": "aggregator / direct",
        "agg_agg": "aggregator / aggregator",
    }
    for key, label in labels.items():
        m = result["models"][key]
        mean = "" if m["mean_pct"] is None else f"{m['mean_pct']:+.1f}%"
        print(f"{label:22s} {m['total_sol']:>10.4f} {mean:>11}")
    gap = result["entry_gap"]
    print(
        f"\nentry aggregator/print: median {gap['agg_over_print_median']} "
        f">10% cheaper on {gap['cheaper_than_print_10pct']}/{gap['n']}"
    )
    if result["direct_quote_anomalies_over_1_5x_print"]:
        print(
            "direct-quote anomalies (>1.5x print): "
            f"{result['direct_quote_anomalies_over_1_5x_print']}"
        )
    print(f"rent if locked: {result['rent_sol_if_locked']:.4f} SOL")
    print(
        "\ncaveat: quotes are not fills. The aggregator entry gap is the whole "
        "profit question; only a real/unsigned fill validates it."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())