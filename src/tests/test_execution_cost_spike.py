"""Tests for the reserve-based execution-cost spike.

These pin the arithmetic and the guard that stops the tool from treating a
stale aggregator quote as a fill. No test asserts that the lane is profitable.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from execution_cost_spike import (  # noqa: E402
    CostConfig,
    decompose,
    explicit_cost,
    fixed_costs,
    format_report,
    quote_diagnostics,
    reserve_impacts,
    route_diagnostics,
    summarize,
)


def trade(
    *,
    mint: str = "MINT",
    entry_ts: int = 1,
    entry_px: float = 1.0,
    exit_px: float = 1.1,
    liquidity: float = 67.4,
    pnl: float = 0.0,
) -> dict:
    return {
        "mint": mint,
        "entry_ts": entry_ts,
        "entry_px": entry_px,
        "exit_px": exit_px,
        "liquidity_sol": liquidity,
        "pnl_sol": pnl,
        "entry_notional_sol": 0.8,
    }


def quote(
    kind: str,
    *,
    mint: str = "MINT",
    entry_ts: int = 1,
    price: float = 1.0,
    out_amount: int = 110_000_000,
    ok: bool = True,
    ms: float = 180.0,
    router: str = "dflow",
) -> dict:
    return {
        "kind": kind,
        "mint": mint,
        "entry_ts": entry_ts,
        "price_sol": price,
        "out_amount": out_amount,
        "ok": ok,
        "ms": ms,
        "router": router,
    }


class ReserveTests(unittest.TestCase):
    def test_impacts_match_the_constant_product_curve(self) -> None:
        buy, sell = reserve_impacts(67.4, 0.1)
        self.assertAlmostEqual(buy, 0.1 / 67.4)
        self.assertAlmostEqual(sell, 0.1 / 67.5)

    def test_zero_liquidity_is_not_a_number(self) -> None:
        buy, sell = reserve_impacts(0.0, 0.1)
        self.assertNotEqual(buy, buy)  # NaN
        self.assertNotEqual(sell, sell)

    def test_explicit_cost_adds_fees_and_both_impacts(self) -> None:
        cost = explicit_cost(67.4, CostConfig())
        expected = 2 * (0.0030 + 0.0010) + (0.1 / 67.4) + (0.1 / 67.5)
        self.assertAlmostEqual(cost["round_trip"], expected)
        self.assertAlmostEqual(cost["per_side"], expected / 2)

    def test_fixed_costs_use_two_transactions(self) -> None:
        fixed = fixed_costs(CostConfig())
        self.assertAlmostEqual(
            fixed["transaction_sol"], 2 * 17_000 / 1_000_000_000
        )
        self.assertAlmostEqual(fixed["ata_rent_pct"], 0.00203928 / 0.1)


class DecomposeTests(unittest.TestCase):
    def test_net_is_gross_minus_explicit_cost(self) -> None:
        row = decompose(trade(), CostConfig())
        self.assertTrue(row["usable"])
        self.assertAlmostEqual(row["gross_return"], 0.1)
        expected = 1.1 * (1 - explicit_cost(67.4, CostConfig())["round_trip"]) - 1
        self.assertAlmostEqual(row["net_return"], expected)

    def test_trade_without_liquidity_is_unusable(self) -> None:
        row = decompose(trade(liquidity=0.0), CostConfig())
        self.assertFalse(row["usable"])


class QuoteDiagnosticsTests(unittest.TestCase):
    def test_gap_failure_rate_and_routers(self) -> None:
        trades = [trade()]
        quotes = [
            quote("entry", price=0.9, ms=180, router="dflow"),
            quote("entry", ok=False, ms=200, router="okx"),
            quote("exit", price=1.08),
        ]
        diag = quote_diagnostics(trades, quotes, 0.1)
        self.assertAlmostEqual(diag["entry_gap_p50"], -0.1)
        self.assertAlmostEqual(diag["exit_gap_p50"], 1.08 / 1.1 - 1)
        self.assertEqual(diag["entry_ok"], 1)
        self.assertEqual(diag["entry_failed"], 1)
        self.assertAlmostEqual(diag["entry_fail_rate"], 0.5)
        self.assertEqual(diag["routers"], {"dflow": 1})
        self.assertEqual(diag["latency_ms_p50"], 180.0)

    def test_quote_marked_uses_the_position_size_not_the_first_print(self) -> None:
        trades = [trade(entry_ts=1), trade(mint="TWO", entry_ts=2)]
        quotes = [
            quote("entry", entry_ts=1),
            quote("entry", mint="TWO", entry_ts=2),
            quote("exit", entry_ts=1),
            quote("exit", mint="TWO", entry_ts=2),
        ]
        diag = quote_diagnostics(trades, quotes, 0.1)
        # Two exits of 0.11 SOL against two 0.10 SOL tickets.
        self.assertAlmostEqual(diag["quote_marked_pnl_sol"], 0.02)


class SummarizeTests(unittest.TestCase):
    def test_summary_reports_both_cost_conventions(self) -> None:
        trades = [trade(entry_ts=1), trade(mint="TWO", entry_ts=2)]
        quotes = [
            quote("entry", entry_ts=1),
            quote("entry", mint="TWO", entry_ts=2),
            quote("exit", entry_ts=1),
            quote("exit", mint="TWO", entry_ts=2),
        ]
        summary = summarize(trades, quotes, CostConfig())
        self.assertEqual(summary["n"], 2)
        self.assertAlmostEqual(summary["gross"]["mean"], 0.1)
        self.assertAlmostEqual(summary["breakeven"]["per_side"], 0.05)
        self.assertGreater(
            summary["net_at_explicit"]["without_rent_sol"],
            summary["net_at_explicit"]["with_rent_sol"],
        )
        self.assertTrue(summary["verdict"]["explicit_under_1_5_per_side"])

    def test_quote_marked_far_from_paper_is_flagged(self) -> None:
        trades = [trade(pnl=0.0)]
        quotes = [quote("entry"), quote("exit", out_amount=200_000_000)]
        summary = summarize(trades, quotes, CostConfig())
        # Quote-marked +0.10 SOL against a recorded 0.00 SOL is not a fill.
        self.assertFalse(summary["verdict"]["quote_marked_matches_paper"])

    def test_no_usable_trades_is_safe(self) -> None:
        summary = summarize([], [], CostConfig())
        self.assertEqual(summary["n"], 0)
        self.assertEqual(format_report(summary), "no usable trades")


class RouteDiagnosticsTests(unittest.TestCase):
    def test_edge_sign_and_aggregation(self) -> None:
        quotes = [
            {
                "route": {
                    "side": "buy",
                    "aggregator_router": "dflow",
                    "aggregator_edge_pct": 0.5,
                },
                "direct": {"age_ms": 120, "fee_rate": 0.003},
            },
            {
                "route": {
                    "side": "buy",
                    "aggregator_router": "okx",
                    "aggregator_edge_pct": -1.0,
                },
                "direct": {"age_ms": 200, "fee_rate": 0.0125},
            },
            {
                "route": {
                    "side": "sell",
                    "aggregator_router": "dflow",
                    "aggregator_edge_pct": 0.2,
                },
                "direct": {"age_ms": 130, "fee_rate": 0.003},
            },
            {"direct": {"ok": False}},
            {"route": {"side": "buy"}},
        ]
        routes = route_diagnostics(quotes)
        self.assertEqual(routes["buy"]["n"], 2)
        self.assertAlmostEqual(routes["buy"]["edge_p50_pct"], -0.25)
        self.assertAlmostEqual(routes["buy"]["aggregator_win_rate"], 0.5)
        self.assertEqual(routes["sell"]["n"], 1)
        self.assertAlmostEqual(routes["direct_fee_rate_p50"], 0.003)
        self.assertAlmostEqual(routes["direct_age_ms_p50"], 130)

    def test_report_prints_the_route_block(self) -> None:
        entry = quote("entry")
        entry["route"] = {
            "side": "buy",
            "aggregator_router": "dflow",
            "aggregator_edge_pct": 0.4,
        }
        entry["direct"] = {"age_ms": 150, "fee_rate": 0.003}
        summary = summarize(
            [trade(pnl=0.0)], [entry, quote("exit")], CostConfig()
        )
        report = format_report(summary)
        self.assertIn("route measurement", report)
        self.assertIn("buy edge p10/50/90", report)
        self.assertIn("direct pool fee p50", report)


if __name__ == "__main__":
    unittest.main()
