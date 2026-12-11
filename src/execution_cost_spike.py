"""Reserve-based execution-cost spike for the v8 stream migrate lane.

The paper lane books a 1.25 %/side fee overlay, but that number is a buffer,
not a measurement: the quote already contains the pool fee, the platform fee
and the swap's price impact. This tool estimates the *explicit* cost of a
0.1 SOL round trip from the pool depth the lane recorded, adds the fixed Solana
fees, and reports the quote diagnostics separately.

It is measurement only: no signing, no broadcast, no strategy change.

Why reserve-based and not quote-based: on the v8 forward sample the entry quote
priced the token ~24 % below the feed entry print (p10 -47 %), and the
quote-marked PnL was +1.24 SOL against a feed PnL of -0.056 SOL. Those quotes
are aggregator routes fetched ~190 ms after the signal, not fills, so they
cannot measure execution cost. The constant-product curve on the recorded pool
depth can.

Usage::

    env PYTHONPATH=src .venv/bin/python src/execution_cost_spike.py \\
        --run-dir output/paper/stream_migrate_v8_firstprint05_20261206
"""

from __future__ import annotations

import argparse
import json
import statistics
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

LAMPORTS_PER_SOL = 1_000_000_000
# oxfile.toml live settings: 2,000 priority + 10,000 Jito tip, plus a 5,000
# lamport signature fee that the cluster charges per transaction.
DEFAULT_PRIORITY_LAMPORTS = 2_000
DEFAULT_TIP_LAMPORTS = 10_000
DEFAULT_NETWORK_LAMPORTS = 5_000
# Rent-exempt minimum for a 165-byte SPL token account. Recoverable by closing
# the account, so it is a capital lock rather than a permanent fee.
DEFAULT_ATA_RENT_SOL = 0.00203928
# The pool fee measured on the v8 cohort: modal 0.30 %/side. The Jupiter
# platform fee is a uniform 0.10 %/side and is already inside outAmount.
DEFAULT_POOL_FEE_PER_SIDE = 0.0030
DEFAULT_PLATFORM_FEE_PER_SIDE = 0.0010


@dataclass(frozen=True)
class CostConfig:
    """Inputs to the cost estimate; every one is stated, none is tuned."""

    notional_sol: float = 0.1
    pool_fee_per_side: float = DEFAULT_POOL_FEE_PER_SIDE
    platform_fee_per_side: float = DEFAULT_PLATFORM_FEE_PER_SIDE
    priority_lamports: int = DEFAULT_PRIORITY_LAMPORTS
    tip_lamports: int = DEFAULT_TIP_LAMPORTS
    network_lamports: int = DEFAULT_NETWORK_LAMPORTS
    ata_rent_sol: float = DEFAULT_ATA_RENT_SOL
    quote_slippage_bps: float = 50.0


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def _median(values: Iterable[float]) -> float | None:
    values = list(values)
    return statistics.median(values) if values else None


def _percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = int(fraction * (len(ordered) - 1))
    return ordered[index]


def reserve_impacts(
    liquidity_sol: float, notional_sol: float
) -> tuple[float, float]:
    """Buy and sell price impact for a small trade on a constant-product pool.

    ``liquidity_sol`` is the quote-side reserve recorded at the trigger. The
    buy pays ``1 + n/Q`` versus spot; the sell runs into the larger ``Q + n``
    reserve left behind by the buy. Both are fractions, not percentages.
    """
    if liquidity_sol <= 0 or notional_sol <= 0:
        return (float("nan"), float("nan"))
    buy = notional_sol / liquidity_sol
    sell = notional_sol / (liquidity_sol + notional_sol)
    return (buy, sell)


def explicit_cost(
    liquidity_sol: float, config: CostConfig
) -> dict[str, float]:
    """Explicit round-trip cost, excluding fixed Solana fees and rent."""
    buy, sell = reserve_impacts(liquidity_sol, config.notional_sol)
    round_trip = (
        2.0 * (config.pool_fee_per_side + config.platform_fee_per_side)
        + buy
        + sell
    )
    return {
        "buy_impact": buy,
        "sell_impact": sell,
        "round_trip": round_trip,
        "per_side": round_trip / 2.0,
    }


def fixed_costs(config: CostConfig) -> dict[str, float]:
    """Per-position fixed costs in SOL and as a fraction of notional."""
    tx_sol = (
        2
        * (config.priority_lamports + config.tip_lamports + config.network_lamports)
        / LAMPORTS_PER_SOL
    )
    return {
        "transaction_sol": tx_sol,
        "transaction_pct": tx_sol / config.notional_sol,
        "ata_rent_sol": config.ata_rent_sol,
        "ata_rent_pct": config.ata_rent_sol / config.notional_sol,
    }


def decompose(trade: dict[str, Any], config: CostConfig) -> dict[str, Any]:
    """One trade's gross edge and reserve-based cost."""
    entry_px = float(trade.get("entry_px") or 0.0)
    exit_px = float(trade.get("exit_px") or 0.0)
    liquidity = float(trade.get("liquidity_sol") or 0.0)
    if entry_px <= 0 or exit_px <= 0 or liquidity <= 0:
        return {"usable": False}
    gross = exit_px / entry_px - 1.0
    cost = explicit_cost(liquidity, config)
    net = (1.0 + gross) * (1.0 - cost["round_trip"]) - 1.0
    return {
        "usable": True,
        "mint": trade.get("mint"),
        "entry_ts": trade.get("entry_ts"),
        "liquidity_sol": liquidity,
        "gross_return": gross,
        "buy_impact": cost["buy_impact"],
        "sell_impact": cost["sell_impact"],
        "explicit_round_trip": cost["round_trip"],
        "explicit_per_side": cost["per_side"],
        "net_return": net,
        "pnl_explicit_sol": config.notional_sol * net,
        "pnl_paper_sol": float(trade.get("pnl_sol") or 0.0),
    }


def quote_diagnostics(
    trades: list[dict[str, Any]],
    quotes: list[dict[str, Any]],
    notional_sol: float = 0.1,
) -> dict[str, Any]:
    """Report the quotes, but never treat their gap to the feed as cost."""
    by_kind: dict[str, list[dict[str, Any]]] = {}
    for row in quotes:
        by_kind.setdefault(str(row.get("kind")), []).append(row)

    def ok(kind: str) -> list[dict[str, Any]]:
        return [row for row in by_kind.get(kind, []) if row.get("ok")]

    def failed(kind: str) -> list[dict[str, Any]]:
        return [row for row in by_kind.get(kind, []) if not row.get("ok")]

    entry_ok = ok("entry")
    exit_ok = ok("exit")
    entry_by_key = {
        (row.get("mint"), row.get("entry_ts")): row for row in entry_ok
    }
    exit_by_key = {
        (row.get("mint"), row.get("entry_ts")): row for row in exit_ok
    }

    entry_gaps: list[float] = []
    exit_gaps: list[float] = []
    quote_marked = 0.0
    paired = 0
    for trade in trades:
        key = (trade.get("mint"), trade.get("entry_ts"))
        entry_q = entry_by_key.get(key)
        exit_q = exit_by_key.get(key)
        entry_px = float(trade.get("entry_px") or 0.0)
        exit_px = float(trade.get("exit_px") or 0.0)
        if entry_q and entry_px > 0 and entry_q.get("price_sol"):
            entry_gaps.append(float(entry_q["price_sol"]) / entry_px - 1.0)
        if exit_q and exit_px > 0 and exit_q.get("price_sol"):
            exit_gaps.append(float(exit_q["price_sol"]) / exit_px - 1.0)
        if entry_q and exit_q and exit_q.get("out_amount"):
            quote_marked += float(exit_q["out_amount"]) / LAMPORTS_PER_SOL
            paired += 1

    latency = [
        float(row["ms"]) for row in entry_ok if row.get("ms") is not None
    ]
    routers: dict[str, int] = {}
    for row in entry_ok:
        router = str(row.get("router") or "unknown")
        routers[router] = routers.get(router, 0) + 1

    return {
        "entry_ok": len(entry_ok),
        "entry_failed": len(failed("entry")),
        "entry_fail_rate": (
            len(failed("entry")) / (len(entry_ok) + len(failed("entry")))
            if entry_ok or failed("entry")
            else None
        ),
        "exit_ok": len(exit_ok),
        "exit_failed": len(failed("exit")),
        "latency_ms_p50": _median(latency),
        "latency_ms_p90": _percentile(latency, 0.9),
        "routers": routers,
        "entry_gap_p50": _median(entry_gaps),
        "entry_gap_p10": _percentile(entry_gaps, 0.1),
        "exit_gap_p50": _median(exit_gaps),
        "quote_marked_pnl_sol": (
            quote_marked - paired * notional_sol if paired else None
        ),
        "paired": paired,
    }


def route_diagnostics(quotes: list[dict[str, Any]]) -> dict[str, Any]:
    """Compare each aggregator quote with the direct pump-amm quote.

    ``aggregator_edge_pct`` is positive when the aggregator is better than the
    direct pool (cheaper buy, richer sell). The direct quote is computed from
    the pool reserves the feed already delivered, so this measures routing and
    latency, not a fill.
    """
    edges: dict[str, list[float]] = {"buy": [], "sell": []}
    ages: list[float] = []
    fee_rates: list[float] = []
    routers: dict[str, int] = {}
    for row in quotes:
        route = row.get("route")
        direct = row.get("direct")
        if not isinstance(route, dict) or not isinstance(direct, dict):
            continue
        side = str(route.get("side") or "")
        edge = route.get("aggregator_edge_pct")
        if side not in edges or edge is None:
            continue
        edges[side].append(float(edge))
        key = f"{side}:{route.get('aggregator_router') or 'unknown'}"
        routers[key] = routers.get(key, 0) + 1
        if direct.get("age_ms") is not None:
            ages.append(float(direct["age_ms"]))
        if direct.get("fee_rate") is not None:
            fee_rates.append(float(direct["fee_rate"]))

    def block(values: list[float]) -> dict[str, Any]:
        if not values:
            return {"n": 0}
        return {
            "n": len(values),
            "edge_p10_pct": _percentile(values, 0.1),
            "edge_p50_pct": _median(values),
            "edge_p90_pct": _percentile(values, 0.9),
            "aggregator_win_rate": (
                sum(1 for value in values if value > 0.0) / len(values)
            ),
        }

    return {
        "buy": block(edges["buy"]),
        "sell": block(edges["sell"]),
        "direct_age_ms_p50": _median(ages),
        "direct_fee_rate_p50": _median(fee_rates),
        "routers": routers,
    }


def summarize(
    trades: list[dict[str, Any]],
    quotes: list[dict[str, Any]],
    config: CostConfig,
) -> dict[str, Any]:
    rows = [row for row in (decompose(t, config) for t in trades) if row["usable"]]
    quote_summary = quote_diagnostics(trades, quotes, config.notional_sol)
    if not rows:
        return {
            "n": 0,
            "quotes": quote_summary,
            "routes": route_diagnostics(quotes),
        }

    n = len(rows)
    gross_sum = sum(row["gross_return"] for row in rows)
    explicit_sum = sum(row["explicit_round_trip"] for row in rows)
    fixed = fixed_costs(config)
    # Break-even per-side overlay: the flat fee at which gross PnL is zero.
    breakeven_side = gross_sum / (2.0 * n)
    explicit_side = explicit_sum / (2.0 * n)
    without_rent = sum(
        config.notional_sol * row["net_return"] for row in rows
    ) - n * fixed["transaction_sol"]
    with_rent = without_rent - n * fixed["ata_rent_sol"]
    round_trip_with_rent = explicit_sum / n + fixed["transaction_pct"] + fixed["ata_rent_pct"]
    paper_pnl = sum(row["pnl_paper_sol"] for row in rows)
    quote_marked = quote_summary["quote_marked_pnl_sol"]
    quote_matches = (
        quote_marked is not None
        and abs(quote_marked - paper_pnl) <= max(0.05, 0.5 * abs(paper_pnl))
    )

    return {
        "n": n,
        "notional_sol": config.notional_sol,
        "gross": {
            "mean": gross_sum / n,
            "median": _median(row["gross_return"] for row in rows),
            "sum_sol": config.notional_sol * gross_sum,
        },
        "paper": {
            "fee_per_side": 0.0125,
            "pnl_sol": paper_pnl,
        },
        "explicit": {
            "per_side": explicit_side,
            "round_trip": explicit_sum / n,
            "pool_fee_per_side": config.pool_fee_per_side,
            "platform_fee_per_side": config.platform_fee_per_side,
            "buy_impact_p50": _median(row["buy_impact"] for row in rows),
            "depth_sol_p50": _median(row["liquidity_sol"] for row in rows),
            "depth_sol_p10": _percentile(
                [row["liquidity_sol"] for row in rows], 0.1
            ),
            "depth_sol_p90": _percentile(
                [row["liquidity_sol"] for row in rows], 0.9
            ),
        },
        "fixed": fixed,
        "breakeven": {
            "per_side": breakeven_side,
            "round_trip": breakeven_side * 2.0,
        },
        "net_at_explicit": {
            "without_rent_sol": without_rent,
            "with_rent_sol": with_rent,
            "round_trip_with_rent": round_trip_with_rent,
            "per_side_with_rent": round_trip_with_rent / 2.0,
        },
        "quotes": quote_summary,
        "routes": route_diagnostics(quotes),
        "verdict": {
            "explicit_under_1_5_per_side": explicit_side <= 0.015,
            "all_in_under_1_5_per_side": round_trip_with_rent / 2.0 <= 0.015,
            "gross_above_explicit": breakeven_side > explicit_side,
            "quote_marked_matches_paper": quote_matches,
        },
    }


def _pct(value: float | None, digits: int = 2) -> str:
    return "-" if value is None else f"{value * 100:+.{digits}f}%"


def _sol(value: float | None) -> str:
    return "-" if value is None else f"{value:+.4f}"


def _ms(value: float | None) -> str:
    return "-" if value is None else f"{value:.0f}"


def _rate(value: float | None) -> str:
    return "-" if value is None else f"{value * 100:.1f}%"


def format_report(summary: dict[str, Any]) -> str:
    if not summary.get("n"):
        return "no usable trades"
    gross = summary["gross"]
    explicit = summary["explicit"]
    fixed = summary["fixed"]
    net = summary["net_at_explicit"]
    quotes = summary["quotes"]
    verdict = summary["verdict"]
    lines = [
        f"trades                     : {summary['n']}  (notional "
        f"{summary['notional_sol']:.2f} SOL)",
        "",
        "gross edge (feed print, before cost)",
        f"  mean / median           : {_pct(gross['mean'])} / "
        f"{_pct(gross['median'])} per trade",
        f"  sum                     : {_sol(gross['sum_sol'])} SOL",
        f"  break-even overlay      : {_pct(summary['breakeven']['per_side'])}"
        "/side",
        "",
        "paper accounting",
        f"  1.25 %/side overlay     : {_sol(summary['paper']['pnl_sol'])} SOL",
        "",
        "measured explicit cost (pool curve)",
        f"  pool depth p10/50/90    : "
        f"{explicit['depth_sol_p10']:.1f} / {explicit['depth_sol_p50']:.1f} / "
        f"{explicit['depth_sol_p90']:.1f} SOL",
        f"  buy impact              : {_pct(explicit['buy_impact_p50'], 3)}/side",
        f"  pool + platform         : "
        f"{_pct(explicit['pool_fee_per_side'] + explicit['platform_fee_per_side'])}"
        "/side",
        f"  explicit                : {_pct(explicit['per_side'], 3)}/side, "
        f"{_pct(explicit['round_trip'], 3)} round trip",
        "",
        "fixed costs",
        f"  priority+tip+network    : {_pct(fixed['transaction_pct'], 3)} "
        "round trip",
        f"  ATA rent (if not closed): {_pct(fixed['ata_rent_pct'], 3)} "
        "per position",
        "",
        "net at measured cost",
        f"  without rent            : {_sol(net['without_rent_sol'])} SOL",
        f"  with rent locked        : {_sol(net['with_rent_sol'])} SOL",
        f"  all-in per side         : "
        f"{_pct(net['per_side_with_rent'], 3)}",
        "",
        "quote diagnostics (not a fill, not a cost)",
        f"  entry ok / failed       : {quotes['entry_ok']} / "
        f"{quotes['entry_failed']}  "
        f"({_rate(quotes['entry_fail_rate'])} fail)",
        f"  exit ok / failed        : {quotes['exit_ok']} / "
        f"{quotes['exit_failed']}",
        f"  entry latency p50/p90   : "
        f"{_ms(quotes['latency_ms_p50'])} / {_ms(quotes['latency_ms_p90'])} ms",
        f"  routers                 : {quotes['routers']}",
        f"  entry quote vs feed     : p10 {_pct(quotes['entry_gap_p10'])}  "
        f"p50 {_pct(quotes['entry_gap_p50'])}",
        f"  exit quote vs feed      : p50 {_pct(quotes['exit_gap_p50'])}",
        f"  quote-marked PnL        : {_sol(quotes['quote_marked_pnl_sol'])} SOL"
        f"  (recorded {_sol(summary['paper']['pnl_sol'])})",
        "",
    ]
    routes = summary.get("routes") or {}
    buy = routes.get("buy") or {"n": 0}
    sell = routes.get("sell") or {"n": 0}
    lines.append("route measurement (aggregator vs direct pump-amm)")
    if buy.get("n"):
        lines.append(
            f"  buy edge p10/50/90      : "
            f"{buy['edge_p10_pct']:+.3f}% / {buy['edge_p50_pct']:+.3f}% / "
            f"{buy['edge_p90_pct']:+.3f}%  "
            f"(aggregator wins {buy['aggregator_win_rate'] * 100:.0f}% of "
            f"{buy['n']})"
        )
    else:
        lines.append("  buy                     : no direct quotes recorded")
    if sell.get("n"):
        lines.append(
            f"  sell edge p10/50/90     : "
            f"{sell['edge_p10_pct']:+.3f}% / {sell['edge_p50_pct']:+.3f}% / "
            f"{sell['edge_p90_pct']:+.3f}%  "
            f"(aggregator wins {sell['aggregator_win_rate'] * 100:.0f}% of "
            f"{sell['n']})"
        )
    else:
        lines.append("  sell                    : no direct quotes recorded")
    if routes.get("direct_fee_rate_p50") is not None:
        lines.append(
            f"  direct pool fee p50     : "
            f"{routes['direct_fee_rate_p50'] * 100:.2f}%/side"
        )
    if routes.get("direct_age_ms_p50") is not None:
        lines.append(
            f"  pool snapshot age p50   : "
            f"{routes['direct_age_ms_p50']:.0f} ms"
        )
    lines.extend(
        [
            "",
            "verdict",
            f"  explicit < 1.5 %/side   : "
            f"{'PASS' if verdict['explicit_under_1_5_per_side'] else 'FAIL'}",
            f"  all-in  < 1.5 %/side    : "
            f"{'PASS' if verdict['all_in_under_1_5_per_side'] else 'FAIL'}",
            f"  gross > explicit cost   : "
            f"{'PASS' if verdict['gross_above_explicit'] else 'FAIL'}",
            f"  quotes behave like fills: "
            f"{'yes' if verdict['quote_marked_matches_paper'] else 'NO'}",
        ]
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--notional-sol", type=float, default=0.1)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    config = CostConfig(notional_sol=args.notional_sol)
    trades = read_jsonl(args.run_dir / "trades.jsonl")
    quotes = read_jsonl(args.run_dir / "quotes.jsonl")
    summary = summarize(trades, quotes, config)
    if args.json:
        print(json.dumps(summary, indent=2, default=str))
    else:
        print(format_report(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
