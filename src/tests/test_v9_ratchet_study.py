"""Tests for the v9 ratchet study.

These pin the harness, not a result: the entry gate is the frozen v8 contract,
the trail triggers on the same 250 ms cadence as the lane and only after a new
peak, costs are applied after the trigger, and a missing mark is a full
write-off.

The archive result is in-sample and lives in the docs; no test asserts an edge.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from stream_migrate_lane import WSOL_MINT  # noqa: E402
from v9_ratchet_study import (  # noqa: E402
    build_rows,
    simulate_ratchet,
    summarize_ratchet,
)
from v9_stop_study import StudyConfig, replay  # noqa: E402


def migrate(
    ts=1_000_000,
    *,
    mint="MINT",
    liquidity=40.0,
    quote=WSOL_MINT,
    pool_id="POOL",
):
    return {
        "action": "migrate",
        "mint": mint,
        "timestamp": ts,
        "quoteInPool": liquidity,
        "quoteMint": quote,
        "pool": "pump-amm",
        "marketCapSol": 400.0,
        "poolId": pool_id,
    }


def buy(ts, px, *, mint="MINT", notional=1.0, pool_id="POOL"):
    return {
        "action": "buy",
        "mint": mint,
        "timestamp": ts,
        "priceSol": px,
        "quoteAmount": notional,
        "quoteMint": WSOL_MINT,
        "tokenAmount": 1_000_000,
        "poolId": pool_id,
    }


BASE = dict(
    tick_ms=100,
    freshness_ms=1_000,
    fee=0.0125,
    notional_sol=0.1,
)


class SimulateRatchetTests(unittest.TestCase):
    def test_horizon_uses_last_mark_at_or_before_deadline(self) -> None:
        result = simulate_ratchet(
            entry_px=1.0,
            entry_ts=0,
            marks=[(100, 1.1), (400, 1.2), (900, 3.0)],
            max_hold_ms=500,
            trail_pct=0.25,
            **BASE,
        )
        self.assertEqual(result["exit_reason"], "horizon")
        self.assertAlmostEqual(result["exit_px"], 1.2)
        self.assertEqual(result["exit_ts"], 500)

    def test_trail_fires_only_after_a_new_peak(self) -> None:
        # Enters at 1.0, runs to 2.0, then gives back to 1.4 (-30 % from peak).
        result = simulate_ratchet(
            entry_px=1.0,
            entry_ts=0,
            marks=[(100, 2.0), (200, 1.4)],
            max_hold_ms=500,
            trail_pct=0.25,
            **BASE,
        )
        self.assertEqual(result["exit_reason"], "trail")
        self.assertAlmostEqual(result["exit_px"], 1.4)
        self.assertEqual(result["exit_ts"], 200)

    def test_rising_marks_do_not_fire_the_trail(self) -> None:
        result = simulate_ratchet(
            entry_px=1.0,
            entry_ts=0,
            marks=[(100, 1.5), (200, 1.8), (400, 2.0)],
            max_hold_ms=500,
            trail_pct=0.10,
            **BASE,
        )
        self.assertEqual(result["exit_reason"], "horizon")
        self.assertAlmostEqual(result["exit_px"], 2.0)

    def test_a_never_rising_position_trails_from_entry(self) -> None:
        # Peak is the entry print, so a monotonic fall hits the trail.
        result = simulate_ratchet(
            entry_px=1.0,
            entry_ts=0,
            marks=[(200, 0.70), (400, 0.90)],
            max_hold_ms=500,
            trail_pct=0.25,
            **BASE,
        )
        self.assertEqual(result["exit_reason"], "trail")
        self.assertAlmostEqual(result["exit_px"], 0.70)

    def test_trail_off_is_pure_horizon(self) -> None:
        result = simulate_ratchet(
            entry_px=1.0,
            entry_ts=0,
            marks=[(100, 2.0), (200, 0.3), (400, 0.9)],
            max_hold_ms=500,
            trail_pct=None,
            **BASE,
        )
        self.assertEqual(result["exit_reason"], "horizon")
        self.assertAlmostEqual(result["exit_px"], 0.9)

    def test_trail_respects_the_cadence(self) -> None:
        # 50 ms is inside the first 100 ms bucket, so it cannot be acted on.
        result = simulate_ratchet(
            entry_px=1.0,
            entry_ts=0,
            marks=[(50, 0.5), (150, 0.7), (400, 1.5)],
            max_hold_ms=500,
            trail_pct=0.25,
            **BASE,
        )
        self.assertEqual(result["exit_reason"], "trail")
        self.assertAlmostEqual(result["exit_px"], 0.7)
        self.assertEqual(result["exit_ts"], 150)

    def test_stale_mark_is_a_write_off(self) -> None:
        result = simulate_ratchet(
            entry_px=1.0,
            entry_ts=0,
            marks=[(100, 1.1)],
            max_hold_ms=500,
            trail_pct=0.25,
            tick_ms=100,
            freshness_ms=50,
            fee=0.0125,
            notional_sol=0.1,
        )
        self.assertEqual(result["exit_reason"], "write_off")
        self.assertIsNone(result["exit_px"])
        self.assertEqual(result["return_pct"], -1.0)
        self.assertAlmostEqual(result["pnl_sol"], -0.1)

    def test_slippage_and_fee_apply_after_the_trigger(self) -> None:
        result = simulate_ratchet(
            entry_px=1.0,
            entry_ts=0,
            marks=[(200, 0.70)],
            max_hold_ms=500,
            trail_pct=0.25,
            entry_slippage_bps=50,
            exit_slippage_bps=50,
            **BASE,
        )
        entry_eff = 1.0 * 1.005
        exit_eff = 0.70 * 0.995
        expected = 0.1 * ((exit_eff / entry_eff) * 0.9875 / 1.0125 - 1.0)
        self.assertAlmostEqual(result["pnl_sol"], expected)

    def test_peak_give_back_is_measured_from_the_peak(self) -> None:
        result = simulate_ratchet(
            entry_px=1.0,
            entry_ts=0,
            marks=[(100, 2.0), (200, 1.5)],
            max_hold_ms=500,
            trail_pct=0.25,
            **BASE,
        )
        self.assertAlmostEqual(result["peak_return"], 1.0)
        self.assertAlmostEqual(result["peak_give_back"], 1.0 - 0.5)

    def test_marks_after_deadline_are_ignored(self) -> None:
        result = simulate_ratchet(
            entry_px=1.0,
            entry_ts=0,
            marks=[(200, 0.9), (900, 0.1)],
            max_hold_ms=500,
            trail_pct=0.25,
            **BASE,
        )
        self.assertEqual(result["exit_reason"], "horizon")
        self.assertAlmostEqual(result["exit_px"], 0.9)


class BuildRowsTests(unittest.TestCase):
    def test_rows_carry_the_baseline_counterfactual(self) -> None:
        events = [
            migrate(),
            buy(1_000_100, 1.0),
            buy(1_000_300, 2.0),
            buy(1_000_500, 1.4),
            buy(1_100_000, 1.4, mint="OTHER"),
        ]
        config = StudyConfig(tick_ms=100, horizon_ms=500)
        result = replay(events, config)
        rows = build_rows(
            result["entries"],
            config,
            [None, 0.25],
            baseline_horizon_ms=500,
            max_hold_ms=500,
        )
        self.assertEqual(len(rows), 2)
        trailed = [row for row in rows if row["trail_pct"] == 0.25][0]
        self.assertEqual(trailed["exit_reason"], "trail")
        # Every row carries the same baseline PnL for that entry.
        self.assertEqual(len({row["baseline_pnl_sol"] for row in rows}), 1)

    def test_summary_counts_trail_exits_and_winners(self) -> None:
        rows = [
            {
                "return_pct": 0.20,
                "pnl_sol": 0.02,
                "exit_reason": "trail",
                "peak_give_back": 0.10,
                "baseline_pnl_sol": -0.01,
            },
            {
                "return_pct": -0.50,
                "pnl_sol": -0.05,
                "exit_reason": "trail",
                "peak_give_back": 0.05,
                "baseline_pnl_sol": 0.03,
            },
            {
                "return_pct": 0.10,
                "pnl_sol": 0.01,
                "exit_reason": "horizon",
                "peak_give_back": 0.00,
                "baseline_pnl_sol": 0.01,
            },
        ]
        stats = summarize_ratchet(rows, 0.0125)
        self.assertEqual(stats["closed"], 3)
        self.assertAlmostEqual(stats["tail40"], 1 / 3, places=3)
        self.assertAlmostEqual(stats["crash60"], 0.0)
        self.assertEqual(stats["trail_exits"], 2)
        # The second trail exit would have been a winner at the 30 s baseline.
        self.assertEqual(stats["trail_winners"], 1)
        self.assertAlmostEqual(stats["delta_vs_baseline_sol"], -0.05)


if __name__ == "__main__":
    unittest.main()
