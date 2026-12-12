"""Tests for the entry/exit routing decomposition.

Pins the quote matching and the four-model arithmetic; no archive or run dir is
required. The real numbers live in docs/ENTRY_ROUTE_GAP.md.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from entry_route_gap import analyze, match_entry_quote, trade_return  # noqa: E402


def trade(mint, out_amount=100, entry_px=1.0, pnl=0.0):
    return {
        "mint": mint,
        "entry_px": entry_px,
        "entry_out_amount": out_amount,
        "pnl_sol": pnl,
    }


def entry_quote(mint, out_amount, agg_px, direct_px):
    return {
        "kind": "entry",
        "mint": mint,
        "ok": True,
        "out_amount": out_amount,
        "price_sol": agg_px,
        "direct": {"price_sol": direct_px},
    }


def exit_quote(mint, agg_px, direct_px):
    return {
        "kind": "exit",
        "mint": mint,
        "ok": True,
        "price_sol": agg_px,
        "direct": {"price_sol": direct_px},
    }


class MatchEntryQuoteTests(unittest.TestCase):
    def test_matches_the_used_out_amount(self) -> None:
        t = trade("M1", out_amount=222)
        quotes = [
            entry_quote("M1", 111, 0.1, 1.0),
            entry_quote("M1", 222, 0.8, 1.0),
        ]
        chosen = match_entry_quote(t, quotes)
        self.assertEqual(chosen["out_amount"], 222)

    def test_trade_return(self) -> None:
        self.assertAlmostEqual(trade_return(1.0, 1.2), 0.2)
        self.assertIsNone(trade_return(None, 1.2))
        self.assertIsNone(trade_return(0.0, 1.2))


class AnalyzeTests(unittest.TestCase):
    def build(self):
        trades = [
            trade("M1", out_amount=100, pnl=0.01),
            trade("M2", out_amount=100, pnl=-0.02),
        ]
        quotes = [
            entry_quote("M1", 100, 0.8, 1.0),
            entry_quote("M2", 100, 1.0, 1.0),
            exit_quote("M1", 1.2, 1.2),
            exit_quote("M2", 0.9, 0.9),
        ]
        return analyze(trades, quotes, notional_sol=0.1)

    def test_models(self) -> None:
        r = self.build()
        self.assertEqual(r["n"], 2)
        self.assertAlmostEqual(r["models"]["paper"]["total_sol"], -0.01)
        # direct entry/exit: (0.2 + -0.1) * 0.1
        self.assertAlmostEqual(r["models"]["direct_direct"]["total_sol"], 0.01)
        # aggregator entry on M1 (0.5) + M2 (-0.1), * 0.1
        self.assertAlmostEqual(r["models"]["agg_direct"]["total_sol"], 0.04)
        self.assertAlmostEqual(r["models"]["agg_direct"]["mean_pct"], 20.0)

    def test_entry_gap(self) -> None:
        r = self.build()
        self.assertAlmostEqual(r["entry_gap"]["agg_over_print_median"], 0.9)
        self.assertEqual(r["entry_gap"]["cheaper_than_print_10pct"], 1)
        self.assertEqual(r["entry_gap"]["n"], 2)

    def test_rent(self) -> None:
        r = self.build()
        self.assertAlmostEqual(r["rent_sol_if_locked"], 0.0041, places=4)

    def test_flags_a_direct_quote_anomaly(self) -> None:
        trades = [trade("M1", out_amount=100)]
        quotes = [
            entry_quote("M1", 100, 1.0, 8.0),  # direct price 8x print
            exit_quote("M1", 1.0, 1.0),
        ]
        r = analyze(trades, quotes, notional_sol=0.1)
        self.assertEqual(len(r["direct_quote_anomalies_over_1_5x_print"]), 1)


if __name__ == "__main__":
    unittest.main()