"""Tests for the v9 stop study.

These pin the harness, not a result: the entry gate is the frozen v8 contract,
the stop triggers on the same 250 ms cadence as the lane, costs are applied
after the trigger, and a missing mark is a full write-off.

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
from v9_stop_study import (  # noqa: E402
    StudyConfig,
    build_rows,
    replay,
    simulate_exit,
    summarize,
)


def migrate(
    ts=1_000_000,
    *,
    mint="MINT",
    liquidity=40.0,
    quote=WSOL_MINT,
    pool_id="POOL",
):
    event = {
        "action": "migrate",
        "mint": mint,
        "timestamp": ts,
        "quoteInPool": liquidity,
        "quoteMint": quote,
        "pool": "pump-amm",
        "marketCapSol": 400.0,
    }
    if pool_id is not None:
        event["poolId"] = pool_id
    return event


def buy(ts, px, *, mint="MINT", notional=1.0, pool_id="POOL"):
    event = {
        "action": "buy",
        "mint": mint,
        "timestamp": ts,
        "priceSol": px,
        "quoteAmount": notional,
        "quoteMint": WSOL_MINT,
        "tokenAmount": 1_000_000,
    }
    if pool_id is not None:
        event["poolId"] = pool_id
    return event


BASE = dict(
    horizon_ms=500,
    tick_ms=100,
    freshness_ms=1_000,
    fee=0.0125,
    notional_sol=0.1,
)


class SimulateExitTests(unittest.TestCase):
    def test_horizon_uses_last_mark_at_or_before_deadline(self) -> None:
        result = simulate_exit(
            entry_px=1.0,
            entry_ts=0,
            marks=[(100, 1.1), (400, 1.2), (900, 3.0)],
            **BASE,
        )
        self.assertEqual(result["exit_reason"], "horizon")
        self.assertAlmostEqual(result["exit_px"], 1.2)
        self.assertEqual(result["exit_ts"], 500)

    def test_stop_triggers_at_first_cadence_mark(self) -> None:
        result = simulate_exit(
            entry_px=1.0,
            entry_ts=0,
            marks=[(50, 0.5), (150, 0.7), (400, 1.5)],
            stop_pct=0.25,
            **BASE,
        )
        # 50 ms is inside the first 100 ms bucket, so it cannot be acted on.
        self.assertEqual(result["exit_reason"], "stop")
        self.assertAlmostEqual(result["exit_px"], 0.7)
        self.assertEqual(result["exit_ts"], 150)

    def test_stop_exactly_at_threshold_fires(self) -> None:
        result = simulate_exit(
            entry_px=1.0,
            entry_ts=0,
            marks=[(200, 0.75)],
            stop_pct=0.25,
            **BASE,
        )
        self.assertEqual(result["exit_reason"], "stop")

    def test_stop_does_not_fire_above_threshold(self) -> None:
        result = simulate_exit(
            entry_px=1.0,
            entry_ts=0,
            marks=[(200, 0.80), (400, 0.90)],
            stop_pct=0.25,
            **BASE,
        )
        self.assertEqual(result["exit_reason"], "horizon")
        self.assertAlmostEqual(result["exit_px"], 0.9)

    def test_stop_ignores_marks_after_deadline(self) -> None:
        result = simulate_exit(
            entry_px=1.0,
            entry_ts=0,
            marks=[(200, 0.9), (900, 0.1)],
            stop_pct=0.25,
            **BASE,
        )
        self.assertEqual(result["exit_reason"], "horizon")
        self.assertAlmostEqual(result["exit_px"], 0.9)

    def test_stale_mark_is_a_write_off(self) -> None:
        result = simulate_exit(
            entry_px=1.0,
            entry_ts=0,
            marks=[(100, 1.1)],
            horizon_ms=500,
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
        result = simulate_exit(
            entry_px=1.0,
            entry_ts=0,
            marks=[(200, 0.70)],
            stop_pct=0.25,
            entry_slippage_bps=50,
            exit_slippage_bps=50,
            **BASE,
        )
        entry_eff = 1.0 * 1.005
        exit_eff = 0.70 * 0.995
        expected = 0.1 * (
            (exit_eff / entry_eff) * 0.9875 / 1.0125 - 1.0
        )
        self.assertAlmostEqual(result["pnl_sol"], expected)


class ReplayTests(unittest.TestCase):
    def run_replay(self, events, *, config=None):
        return replay(events, config or StudyConfig())

    def test_entry_gate_matches_v8(self) -> None:
        events = [
            migrate(mint="GOOD"),
            buy(1_000_100, 1.0, mint="GOOD", notional=1.0),
            migrate(mint="DUST"),
            buy(1_000_050, 1.0, mint="DUST", notional=0.4),
            buy(1_000_400, 1.0, mint="DUST", notional=2.0),
            migrate(mint="LATE"),
            buy(1_000_200, 1.0, mint="LATE", notional=1.0),
            migrate(mint="THIN", liquidity=20.0),
            buy(1_000_050, 1.0, mint="THIN", notional=1.0),
            migrate(mint="USDC", quote="USDC"),
            buy(1_000_050, 1.0, mint="USDC", notional=1.0),
            buy(1_100_000, 1.0, mint="OTHER"),
        ]
        result = self.run_replay(events)
        self.assertEqual([entry.mint for entry in result["entries"]], ["GOOD"])
        self.assertEqual(result["skips"]["first_print_too_small"], 1)
        self.assertEqual(result["skips"]["entry_window_expired"], 1)
        self.assertEqual(result["skips"]["liquidity_or_pool"], 1)
        self.assertEqual(result["skips"]["non_wsol_quote"], 1)

    def test_position_censored_when_horizon_is_past_the_source(self) -> None:
        events = [
            migrate(),
            buy(1_000_100, 1.0),
        ]
        result = self.run_replay(events)
        self.assertEqual(len(result["entries"]), 0)
        self.assertEqual(result["censored"], 1)

    def test_marks_are_collected_until_the_horizon(self) -> None:
        events = [
            migrate(),
            buy(1_000_100, 1.0),
            buy(1_010_000, 1.5),
            buy(1_020_000, 0.8),
            buy(1_100_000, 0.8, mint="OTHER"),
        ]
        result = self.run_replay(events)
        self.assertEqual(len(result["entries"]), 1)
        entry = result["entries"][0]
        self.assertEqual([price for _, price in entry.marks], [1.0, 1.5, 0.8])

    def test_foreign_pool_marks_and_entries_are_rejected(self) -> None:
        events = [
            migrate(pool_id="POOL-A"),
            buy(1_000_050, 1.0, pool_id="POOL-B"),
            buy(1_000_100, 2.0, pool_id="POOL-A"),
            buy(1_010_000, 3.0, pool_id="POOL-B"),
            buy(1_020_000, 4.0, pool_id=None),
            buy(1_030_000, 5.0, pool_id="POOL-A"),
            buy(1_100_000, 6.0, mint="OTHER"),
        ]
        result = self.run_replay(events)
        self.assertEqual(len(result["entries"]), 1)
        entry = result["entries"][0]
        self.assertEqual(entry.pool_id, "POOL-A")
        self.assertEqual(entry.entry_px, 2.0)
        self.assertEqual([price for _, price in entry.marks], [2.0, 5.0])
        self.assertEqual(entry.foreign_prints, 1)
        self.assertEqual(entry.unknown_pool_prints, 1)
        self.assertEqual(result["skips"]["entry_foreign_pool_print"], 1)

    def test_migration_without_pool_id_is_skipped(self) -> None:
        result = self.run_replay(
            [
                migrate(pool_id=None),
                buy(1_000_100, 1.0, pool_id="POOL"),
            ]
        )
        self.assertEqual(result["entries"], [])
        self.assertEqual(result["skips"]["missing_pool_id"], 1)

    def test_replay_records_the_first_print_signer(self) -> None:
        # The first qualifying BUY print's txSigner is the wallet a smart-money
        # gate would label against CabalSpy; later prints must not overwrite it.
        events = [
            migrate(),
            {**buy(1_000_100, 1.0), "txSigner": "WALLET_A"},
            {**buy(1_010_000, 1.5), "txSigner": "WALLET_B"},
            buy(1_100_000, 0.8, mint="OTHER"),
        ]
        result = self.run_replay(events)
        self.assertEqual(len(result["entries"]), 1)
        self.assertEqual(result["entries"][0].first_print_signer, "WALLET_A")


class BuildRowsTests(unittest.TestCase):
    def test_rows_carry_the_horizon_counterfactual(self) -> None:
        events = [
            migrate(),
            buy(1_000_100, 1.0),
            buy(1_000_300, 0.6),
            buy(1_100_000, 0.6, mint="OTHER"),
        ]
        config = StudyConfig(tick_ms=100)
        result = replay(events, config)
        rows = build_rows(result["entries"], config, [None, 0.25])
        self.assertEqual(len(rows), 2)
        baseline = [row for row in rows if row["stop_pct"] is None][0]
        stopped = [row for row in rows if row["stop_pct"] == 0.25][0]
        self.assertEqual(baseline["pnl_sol"], baseline["horizon_pnl_sol"])
        self.assertEqual(stopped["exit_reason"], "stop")
        self.assertAlmostEqual(stopped["horizon_return"], -0.4, places=6)

    def test_summary_counts_tail_and_stopped_winners(self) -> None:
        rows = [
            {
                "return_pct": -0.50,
                "pnl_sol": -0.05,
                "exit_reason": "stop",
                "horizon_pnl_sol": 0.10,
            },
            {
                "return_pct": 0.10,
                "pnl_sol": 0.01,
                "exit_reason": "horizon",
                "horizon_pnl_sol": 0.01,
            },
        ]
        stats = summarize(rows, 0.0125)
        self.assertEqual(stats["closed"], 2)
        self.assertAlmostEqual(stats["tail40"], 0.5)
        self.assertAlmostEqual(stats["crash60"], 0.0)
        self.assertEqual(stats["stopped"], 1)
        self.assertEqual(stats["stopped_winners"], 1)
        self.assertAlmostEqual(stats["delta_vs_horizon_sol"], -0.15)


if __name__ == "__main__":
    unittest.main()
