#!/usr/bin/env python3
"""Reconcile fee tiers and quote accounting for a stream-migrate run.

Read-only research tool. It does not change a lane, a run directory, a cost
constant or a frozen result.

The project has four different numbers that all look like "PnL" or "fee" and
were measured on different cohorts:

* ``trades.jsonl pnl_sol`` -- feed entry/exit prints with the flat 1.25 %/side
  broker overlay;
* ``quotes.jsonl quote_pnl_sol`` -- the entry-quote -> exit-quote round trip,
  where both AMM fees and price impacts are already inside the quote amounts
  (no second fee is subtracted);
* the hybrid read -- feed entry print marked at the recorded Jupiter exit
  quote, with only an explicit entry-side paper overlay because the exit quote
  already includes exit fees and impact;
* the both-quotes shadow -- entry quote tokens marked at the exit quote.

This tool labels and sums each of those separately, classifies the selected
pool and route plan, reconciles the observed fee label with pump.fun's
published canonical/non-canonical tiers, and reports the reserve-model pool
component beside them. It never calls the quote or reserve figures executable
fills.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from execution_simulator import direct_buy_quote, direct_sell_quote  # noqa: E402

WSOL = "So11111111111111111111111111111111111111112"
CANONICAL_LT_420_FEE = 0.0125
CANONICAL_420_1470_FEE = 0.0120
NON_CANONICAL_FEE = 0.0030
FEE_TOL = 0.0005
DEFAULT_OVERLAY = 0.0125
DEFAULT_NOTIONAL_SOL = 0.2


def read_jsonl(path: Path) -> list[dict[str, Any]]:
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
            except ValueError:
                continue
            if isinstance(row, dict):
                rows.append(row)
    return rows


def _float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return out if math.isfinite(out) else None


def _int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _table_label(
    pool: str | None,
    mcap_sol: float | None,
    *,
    pool_type: str | None = None,
) -> str:
    """Classify a selected pool against pump.fun's published fee tiers.

    Canonical SOL-quoted ``pump-amm`` pools use 1.25 %/side below 420 SOL market
    cap and 1.20 %/side from 420 to below 1,470 SOL. A pool explicitly labelled
    ``non_canonical`` uses 0.30 %. Any other venue or missing pool label is
    deliberately ``unknown_venue`` / ``pool_unknown`` rather than inheriting
    PumpSwap's non-canonical tier. Market caps above 1,470 SOL also stay
    unknown instead of being guessed.
    """
    normalised_type = (pool_type or "").strip().lower()
    if normalised_type == "non_canonical":
        return "non_canonical"
    if normalised_type not in ("", "canonical", "canonical_amm"):
        return "unknown_venue"
    normalised = (pool or "").strip().lower()
    if not normalised:
        return "pool_unknown"
    if normalised != "pump-amm":
        return "unknown_venue"
    if mcap_sol is None:
        return "canonical_mcap_unknown"
    if mcap_sol < 420.0:
        return "canonical_lt_420"
    if mcap_sol < 1470.0:
        return "canonical_420_1470"
    return "canonical_above_1470_unknown"


def expected_fee_for_label(label: str) -> float | None:
    if label == "canonical_lt_420":
        return CANONICAL_LT_420_FEE
    if label == "canonical_420_1470":
        return CANONICAL_420_1470_FEE
    if label == "non_canonical":
        return NON_CANONICAL_FEE
    return None


def _pick_quotes(
    quotes: Iterable[dict[str, Any]],
) -> dict[tuple[str, str, str], dict[str, Any]]:
    """Last row for each (kind, mint, entry_ts) key."""
    out: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in quotes:
        kind = str(row.get("kind") or "")
        mint = str(row.get("mint") or "")
        entry_ts = _int(row.get("entry_ts"))
        if kind not in ("entry", "roundtrip", "exit") or not mint:
            continue
        if entry_ts is None:
            continue
        out[(kind, mint, str(entry_ts))] = row
    return out


def _observed_fee(quote_row: dict[str, Any], trade: dict[str, Any]) -> float | None:
    for row in (trade, quote_row):
        for key in ("migration_pool_fee_rate",):
            value = _float(row.get(key))
            if value is not None:
                return value
    direct = quote_row.get("direct")
    if isinstance(direct, dict):
        for key in ("pool_fee_rate", "fee_rate"):
            value = _float(direct.get(key))
            if value is not None:
                return value
    return None


def _route_hops(quote_row: dict[str, Any]) -> list[dict[str, Any]]:
    route_plan = quote_row.get("route_plan")
    if isinstance(route_plan, list):
        return [hop for hop in route_plan if isinstance(hop, dict)]
    return []


def _resolve_notional(
    quote_row: dict[str, Any],
    trade: dict[str, Any],
    default_notional: float,
) -> float:
    for row in (quote_row, trade):
        value = _float(row.get("notional_sol"))
        if value is not None and value > 0:
            return value
    return default_notional


def _pnl_summary(pnls: list[float]) -> dict[str, Any]:
    if not pnls:
        return {"n": 0, "pnl_sol": 0.0}
    gains = sum(x for x in pnls if x > 0)
    losses = -sum(x for x in pnls if x < 0)
    return {
        "n": len(pnls),
        "pnl_sol": sum(pnls),
        "mean_sol": statistics.mean(pnls),
        "median_sol": statistics.median(pnls),
        "win_rate": sum(1 for x in pnls if x > 0) / len(pnls),
        "profit_factor": (gains / losses) if losses > 0 else None,
    }


def _hybrid_pnl(
    entry_px: float,
    exit_quote_px: float | None,
    *,
    entry_overlay: float,
    notional_sol: float,
) -> float | None:
    """Feed entry print -> net Jupiter exit quote price.

    The exit quote output already reflects the route's sell fee and price
    impact, so only the entry side gets the explicit paper overlay:
    ``N * ((exit_px / entry_px) * (1 - entry_overlay) - 1)``. Subtracting an
    exit-side overlay again would double-count exit costs.
    """
    if entry_px <= 0 or exit_quote_px is None or exit_quote_px <= 0:
        return None
    ratio = min(exit_quote_px / entry_px, 10.99)
    return notional_sol * (ratio * (1.0 - entry_overlay) - 1.0)


def _both_quotes_pnl(
    exit_row: dict[str, Any],
    *,
    notional_sol: float,
) -> float | None:
    if not exit_row.get("ok"):
        return None
    value = _float(exit_row.get("quote_pnl_sol"))
    if value is not None:
        return value
    out_amount = _float(exit_row.get("out_amount"))
    if out_amount is None:
        return None
    return out_amount / 1_000_000_000.0 - notional_sol


def _reserve_roundtrip(
    quote_row: dict[str, Any],
    notional_sol: float,
) -> tuple[float | None, str | None]:
    """Pool+impact return from the direct snapshot, with no overlay.

    Reads only the direct block. The snapshot fee rate is the route fee label;
    the reserve curve already includes both sides' fee and price impact. This
    is the pool component, not a wallet debit and not a route quote.
    """
    direct = quote_row.get("direct")
    if not isinstance(direct, dict) or not direct.get("ok"):
        return None, "no_direct_snapshot"
    token_reserve = _float(direct.get("token_reserve"))
    quote_reserve = _float(direct.get("quote_reserve"))
    fee_rate = _float(direct.get("fee_rate"))
    if token_reserve is None or quote_reserve is None or fee_rate is None:
        return None, "incomplete_direct_snapshot"
    try:
        buy = direct_buy_quote(
            token_reserve, quote_reserve, fee_rate, notional_sol
        )
        sell = direct_sell_quote(
            token_reserve, quote_reserve, fee_rate, buy["token_out"]
        )
    except ValueError as exc:
        return None, f"direct_quote_rejected:{exc}"
    return sell["quote_net_sol"] / notional_sol - 1.0, None


def reconcile(
    trades: list[dict[str, Any]],
    quotes: list[dict[str, Any]],
    *,
    overlay: float = DEFAULT_OVERLAY,
    default_notional_sol: float = DEFAULT_NOTIONAL_SOL,
    first: int | None = None,
) -> dict[str, Any]:
    if first is not None and first >= 0:
        trades = trades[:first]
    by_key = _pick_quotes(quotes)

    mark_pnls: list[float] = []
    quote_pnls: list[float] = []
    hybrid_pnls: list[float] = []
    both_quotes_pnls: list[float] = []
    reserve_returns: list[float] = []
    reserve_skips: Counter[str] = Counter()

    status: Counter[str] = Counter()
    tier_counts: Counter[str] = Counter()
    fee_label_counts: Counter[str] = Counter()
    fee_match: Counter[str] = Counter()
    fee_mismatch_detail: Counter[str] = Counter()
    route_counts: Counter[str] = Counter()
    route_labels: Counter[str] = Counter()
    route_hop_labels: Counter[str] = Counter()
    route_amms: Counter[str] = Counter()
    route_hop_counts: Counter[str] = Counter()
    selected_pool_match: Counter[str] = Counter()
    multi_hop_trades = 0
    foreign_direct_pools = 0
    tier_observed: dict[str, Counter[str]] = defaultdict(Counter)

    for trade in trades:
        mint = str(trade.get("mint") or "")
        entry_ts = _int(trade.get("entry_ts"))
        key_ts = str(entry_ts) if entry_ts is not None else ""
        exit_row = by_key.get(("exit", mint, key_ts), {})
        entry_row = by_key.get(("entry", mint, key_ts), {})
        roundtrip_row = by_key.get(("roundtrip", mint, key_ts), {})
        notional = _resolve_notional(exit_row or roundtrip_row, trade, default_notional_sol)

        pnl = _float(trade.get("pnl_sol"))
        if pnl is not None:
            mark_pnls.append(pnl)

        both = _both_quotes_pnl(exit_row, notional_sol=notional)
        if both is not None:
            both_quotes_pnls.append(both)
            quote_pnls.append(both)
            status["both_quotes_present"] += 1
        else:
            status["both_quotes_missing"] += 1

        entry_px = _float(trade.get("entry_px"))
        exit_px_quote = _float(exit_row.get("price_sol")) if exit_row else None
        hybrid = _hybrid_pnl(
            entry_px or 0.0,
            exit_px_quote,
            entry_overlay=overlay,
            notional_sol=notional,
        )
        if hybrid is not None:
            hybrid_pnls.append(hybrid)
        else:
            status["hybrid_missing"] += 1

        # Pool / fee-tier classification. A missing or foreign venue is not
        # silently treated as a canonical pump-amm pool.
        pool = trade.get("pool")
        mcap = _float(trade.get("mcap_sol"))
        label = _table_label(pool, mcap, pool_type=trade.get("pool_type"))
        tier_counts[label] += 1
        observed = _observed_fee(exit_row or roundtrip_row or entry_row, trade)
        if observed is None:
            fee_label_counts["missing"] += 1
        else:
            fee_label_counts[f"{observed:.6g}"] += 1
            tier_observed[label][f"{observed:.6g}"] += 1
        expected = expected_fee_for_label(label)
        if observed is None or expected is None:
            fee_match["unknown"] += 1
        elif abs(observed - expected) <= FEE_TOL:
            fee_match["match"] += 1
        else:
            fee_match["mismatch"] += 1
            fee_mismatch_detail[f"{label}:observed={observed:.6g}"] += 1

        # Selected pool vs route plan vs direct snapshot. Every route hop is
        # reported: a multi-hop route that touches the selected pool also
        # touches other venues and must not be called a selected-pool route.
        selected = str(trade.get("migration_pool_id") or "").strip()
        hops: list[dict[str, Any]] = []
        for candidate in (roundtrip_row, exit_row, entry_row):
            hops = _route_hops(candidate)
            if hops:
                break
        if not hops:
            route_counts["no_route_plan"] += 1
        else:
            route_counts["route_plan"] += 1
            route_hop_counts[str(len(hops))] += 1
            if len(hops) > 1:
                multi_hop_trades += 1
            amms: list[str] = []
            for index, hop in enumerate(hops):
                route_label = str(hop.get("label") or "unknown")
                route_labels[route_label] += 1
                route_hop_labels[f"hop{index}:{route_label}"] += 1
                route_amm = str(hop.get("amm") or "").strip()
                amms.append(route_amm)
                route_amms[route_amm or "missing"] += 1
            if not selected:
                selected_pool_match["selected_pool_unknown"] += 1
            elif all(amms) and all(amm == selected for amm in amms):
                selected_pool_match["route_matches_selected"] += 1
            elif selected in amms:
                selected_pool_match["route_includes_selected_with_others"] += 1
            elif all(amms):
                selected_pool_match["route_foreign"] += 1
            else:
                selected_pool_match["route_amm_missing"] += 1
            direct = exit_row.get("direct") if exit_row else None
            if isinstance(direct, dict) and direct.get("pool_id"):
                if not selected:
                    selected_pool_match["direct_unknown"] += 1
                elif str(direct["pool_id"]) != selected:
                    foreign_direct_pools += 1
                    selected_pool_match["direct_foreign"] += 1
                else:
                    selected_pool_match["direct_match"] += 1

        reserve_return, skip = _reserve_roundtrip(exit_row, notional)
        if reserve_return is not None:
            reserve_returns.append(reserve_return)
        elif skip:
            reserve_skips[skip] += 1

    observed_rates = Counter(
        {
            k: v
            for k, v in fee_label_counts.items()
            if k != "missing"
        }
    )
    return {
        "sampled_trades": len(trades),
        "accounting": {
            "feed_mark_with_overlay": {
                **_pnl_summary(mark_pnls),
                "label": "trades.jsonl pnl_sol: feed marks + flat overlay",
                "overlay_per_side": overlay,
            },
            "both_quotes_shadow": {
                **_pnl_summary(both_quotes_pnls),
                "label": (
                    "entry quote tokens -> exit quote out_amount; "
                    "quotes already include fees and impact; no second fee; "
                    "not a fill or arbitrage"
                ),
            },
            "hybrid_feed_entry_jupiter_exit": {
                **_pnl_summary(hybrid_pnls),
                "entry_overlay_per_side": overlay,
                "exit_cost_already_in_quote": True,
                "label": (
                    "feed entry print -> Jupiter exit quote price; exit quote "
                    "already nets exit fees and impact, so only the entry side "
                    "gets the paper overlay; not an executable result"
                ),
            },
            "quote_pnl_sol": {
                **_pnl_summary(quote_pnls),
                "note": "same formula as both_quotes_shadow; fills from out_amount when field absent",
            },
        },
        "fees": {
            "tier_counts": dict(sorted(tier_counts.items())),
            "observed_fee_label_counts": dict(sorted(fee_label_counts.items())),
            "observed_fee_rates": dict(sorted(observed_rates.items())),
            "label_vs_tier": dict(sorted(fee_match.items())),
            "mismatch_detail": dict(sorted(fee_mismatch_detail.items())),
            "tier_observed_fee": {
                tier: dict(sorted(counter.items()))
                for tier, counter in sorted(tier_observed.items())
            },
            "canonical_tiers": {
                "canonical_lt_420": CANONICAL_LT_420_FEE,
                "canonical_420_1470": CANONICAL_420_1470_FEE,
                "non_canonical": NON_CANONICAL_FEE,
            },
        },
        "route_provenance": {
            "route_counts": dict(sorted(route_counts.items())),
            "route_plan_labels": dict(sorted(route_labels.items())),
            "route_hop_labels": dict(sorted(route_hop_labels.items())),
            "route_plan_amms": dict(sorted(route_amms.items())),
            "route_hop_counts": dict(sorted(route_hop_counts.items())),
            "multi_hop_trades": multi_hop_trades,
            "pool_checks": dict(sorted(selected_pool_match.items())),
            "foreign_direct_pools": foreign_direct_pools,
        },
        "reserve_model_component": {
            **_pnl_summary(reserve_returns),
            "mean_return": (
                statistics.mean(reserve_returns) if reserve_returns else None
            ),
            "median_return": (
                statistics.median(reserve_returns) if reserve_returns else None
            ),
            "skips": dict(sorted(reserve_skips.items())),
            "label": (
                "direct snapshot constant-product buy+sell return; pool fee "
                "and price impact only, no route/platform/priority/slippage "
                "and not a wallet debit"
            ),
        },
        "warnings": [
            "quote and reserve figures are not executable fills or arbitrage",
            "hybrid applies only an entry-side overlay because the exit quote "
            "already includes exit fees and impact",
            "reserve-delta marks the pool component only, not full wallet debit",
            "a historical direct snapshot keyed by mint can be a foreign pool; "
            "use migration_pool_id when present",
            "foreign or unknown venues are classified as unknown_venue, not "
            "assigned PumpSwap's non-canonical fee tier",
            "multi-hop route plans are reported hop by hop; touching the "
            "selected pool among other venues is not a selected-pool-only route",
            "fee labels must be classified by selected pool and mcap tier before "
            "any cost is treated as final",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path)
    parser.add_argument("--trades", type=Path)
    parser.add_argument("--quotes", type=Path)
    parser.add_argument("--overlay", type=float, default=DEFAULT_OVERLAY)
    parser.add_argument(
        "--notional-sol", type=float, default=DEFAULT_NOTIONAL_SOL
    )
    parser.add_argument(
        "--first",
        type=int,
        default=None,
        help="only the first N trade rows (e.g. 300 for a checkpoint read)",
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    trades_path = args.trades
    quotes_path = args.quotes
    if args.run_dir is not None:
        trades_path = trades_path or args.run_dir / "trades.jsonl"
        quotes_path = quotes_path or args.run_dir / "quotes.jsonl"
    if trades_path is None or quotes_path is None:
        parser.error("--run-dir or both --trades and --quotes are required")
    result = reconcile(
        read_jsonl(trades_path),
        read_jsonl(quotes_path),
        overlay=args.overlay,
        default_notional_sol=args.notional_sol,
        first=args.first,
    )
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    print(f"sampled trades: {result['sampled_trades']}")
    for name, block in result["accounting"].items():
        if not block.get("n"):
            print(f"{name:32s} n=0")
            continue
        pf = block.get("profit_factor")
        pf_txt = f"{pf:.2f}" if isinstance(pf, (int, float)) else "n/a"
        print(
            f"{name:32s} n={block['n']:4d} pnl={block['pnl_sol']:+8.4f} "
            f"mean={block['mean_sol']:+.6f} median={block['median_sol']:+.6f} "
            f"PF={pf_txt}"
        )
    print("fee tiers:", result["fees"]["tier_counts"])
    print("observed fee labels:", result["fees"]["observed_fee_label_counts"])
    print("label vs tier:", result["fees"]["label_vs_tier"])
    print("route pools:", result["route_provenance"]["pool_checks"])
    print("route labels:", result["route_provenance"]["route_plan_labels"])
    print(
        "reserve component:",
        result["reserve_model_component"].get("n", 0),
        "mean return",
        result["reserve_model_component"].get("mean_return"),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
