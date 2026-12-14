"""Tests for the reserve-derived capacity curve.

The script is analysis-only; these pin that the arithmetic is the pool's
constant-product math (monotone in size, capacity solves the target) and that
it reads the run-directory schema the lane actually writes.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import capacity_curve  # noqa: E402


def _snapshot(quote_reserve: float = 100.0, token_reserve: float = 1.0e9) -> dict:
    return {
        "ok": True,
        "source": "pump-amm-reserves",
        "pool": "pump-amm",
        "pool_id": "POOL",
        "reserve_model": "amm_virtual_quote",
        "token_reserve": token_reserve,
        "quote_reserve": quote_reserve,
        "fee_rate": 0.012,
        "snapshot_ts": 1_000_000,
    }


class CapacityCurveTests(unittest.TestCase):
    def test_entry_impact_grows_with_size(self) -> None:
        snap = _snapshot()
        _, small = capacity_curve.entry_impact_pct(snap, 0.2)
        _, larger = capacity_curve.entry_impact_pct(snap, 1.0)
        _, huge = capacity_curve.entry_impact_pct(snap, 5.0)
        self.assertGreater(small, 0.0)
        self.assertLess(small, 0.5)  # 0.2 SOL in a 100 SOL pool is ~0.4 %
        self.assertGreater(larger, small)
        self.assertGreater(huge, larger)

    def test_capacity_solves_the_target_impact(self) -> None:
        snap = _snapshot()
        cap = capacity_curve.capacity_sol(snap, 1.0)
        self.assertIsNotNone(cap)
        _, impact = capacity_curve.entry_impact_pct(snap, cap)
        self.assertAlmostEqual(impact, 1.0, delta=1e-3)
        _, over = capacity_curve.entry_impact_pct(snap, cap * 1.01)
        self.assertGreater(over, 1.0)

    def test_deeper_pool_has_more_capacity(self) -> None:
        shallow = capacity_curve.capacity_sol(_snapshot(quote_reserve=30.0), 1.0)
        deep = capacity_curve.capacity_sol(_snapshot(quote_reserve=300.0), 1.0)
        self.assertGreater(deep, shallow * 5.0)

    def test_curve_row_prices_the_round_trip(self) -> None:
        entry = _snapshot()
        exit_snapshot = _snapshot(quote_reserve=90.0)
        row = capacity_curve.curve_row(entry, exit_snapshot, 0.2)
        self.assertIsNotNone(row)
        # Both AMM fees (2 x 1.2 %) are inside the round trip.
        self.assertLess(row["round_trip_return"], -0.02)
        self.assertGreater(row["exit_impact_pct"], 0.0)

    def test_paired_snapshots_join_entry_and_exit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            rows = [
                {"kind": "entry", "mint": "A", "entry_ts": 10, "direct": _snapshot()},
                {"kind": "exit", "mint": "A", "entry_ts": 10, "direct": _snapshot()},
                {"kind": "entry", "mint": "B", "entry_ts": 11, "direct": {"ok": False}},
            ]
            (run_dir / "quotes.jsonl").write_text(
                "\n".join(json.dumps(row) for row in rows) + "\n",
                encoding="utf-8",
            )
            pairs = capacity_curve.paired_snapshots(run_dir)
            self.assertEqual(len(pairs), 1)
            self.assertTrue(pairs[0][0]["ok"])

    def test_report_has_one_row_per_size(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            rows = [
                {"kind": "entry", "mint": "A", "entry_ts": 10, "direct": _snapshot()},
                {"kind": "exit", "mint": "A", "entry_ts": 10, "direct": _snapshot()},
            ]
            (run_dir / "quotes.jsonl").write_text(
                "\n".join(json.dumps(row) for row in rows) + "\n",
                encoding="utf-8",
            )
            report = capacity_curve.build_report(run_dir, sizes=(0.1, 0.2))
            self.assertEqual(report["paired_trades"], 1)
            self.assertEqual(
                [row["size_sol"] for row in report["sizes"]], [0.1, 0.2]
            )
            markdown = capacity_curve.format_markdown(report)
            self.assertIn("| 0.2 |", markdown)
            self.assertIn("capacity", markdown.lower())


if __name__ == "__main__":
    unittest.main()
