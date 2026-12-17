"""Tests for the historical selected-pool re-mark tool."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from pool_locked_remark import (  # noqa: E402
    _pipeline_lines,
    load_trades,
    remark_from_files,
    required_hours,
)
from stream_migrate_lane import trade_return  # noqa: E402

BASE = int(datetime(2026, 12, 13, 15, tzinfo=timezone.utc).timestamp() * 1000)


def _migrate(mint, ts, pool_id="POOL-A"):
    event = {
        "action": "migrate",
        "mint": mint,
        "timestamp": ts,
        "quoteInPool": 40.0,
        "quoteMint": "So11111111111111111111111111111111111111112",
        "pool": "pump-amm",
        "marketCapSol": 400.0,
        "priceSol": 1.0,
    }
    if pool_id is not None:
        event["poolId"] = pool_id
    return event


def _trade_print(mint, ts, px, pool_id="POOL-A", action="buy"):
    event = {
        "action": action,
        "mint": mint,
        "timestamp": ts,
        "priceSol": px,
        "quoteAmount": 1.0,
        "quoteMint": "So11111111111111111111111111111111111111112",
    }
    if pool_id is not None:
        event["poolId"] = pool_id
    return event


def _trade_row(mint, trigger_ts, entry_ts, exit_ts, entry_px, exit_px, pnl):
    return {
        "mint": mint,
        "trigger_ts": trigger_ts,
        "entry_ts": entry_ts,
        "exit_ts": exit_ts,
        "entry_px": entry_px,
        "exit_px": exit_px,
        "pnl_sol": pnl,
    }


class PoolLockedRemarkTests(unittest.TestCase):
    def _run(self, events, trades):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "2026-12-13_15.jsonl"
            path.write_text(
                "\n".join(
                    json.dumps(e, separators=(",", ":")) for e in events
                )
                + "\n",
                encoding="utf-8",
            )
            return remark_from_files(trades, [path])

    def test_matching_entry_is_remarked_from_the_selected_pool(self) -> None:
        entry_ts = BASE + 100
        exit_ts = BASE + 30_100
        rec_ret, rec_pnl = trade_return(1.0, 9.0, fee=0.0125, notional_sol=0.2)
        trades = [
            _trade_row(
                "M1", BASE, entry_ts, exit_ts, 1.0, 9.0, rec_pnl
            )
        ]
        events = [
            _migrate("M1", BASE, "POOL-A"),
            _trade_print("M1", entry_ts, 1.0, "POOL-A"),
            _trade_print("M1", BASE + 1_000, 2.0, "POOL-A"),
            _trade_print("M1", BASE + 2_000, 3.0, None),
            _trade_print("M1", BASE + 3_000, 5.0, "POOL-A"),
            _trade_print("M1", BASE + 5_000, 9.0, "POOL-B"),
            # After the deadline: must not be used for either mark.
            _trade_print("M1", exit_ts + 1, 99.0, "POOL-A"),
        ]
        details, summary = self._run(events, trades)
        d = details[0]
        self.assertEqual(d["status"], "pool_locked")
        self.assertEqual(d["migration_pool_id"], "POOL-A")
        self.assertEqual(d["entry_pool_id"], "POOL-A")
        self.assertEqual(d["locked_exit_px"], 5.0)
        self.assertEqual(d["locked_prints_n"], 3)
        self.assertEqual(d["foreign_prints"], 1)
        self.assertEqual(d["unknown_prints"], 1)
        self.assertTrue(d["validation_matches_recorded_exit"])
        exp_ret, exp_pnl = trade_return(
            1.0, 5.0, fee=0.0125, notional_sol=0.2
        )
        self.assertAlmostEqual(d["locked_return_pct"], exp_ret)
        self.assertAlmostEqual(d["locked_pnl_sol"], exp_pnl)
        self.assertEqual(summary["status_counts"], {"pool_locked": 1})
        self.assertEqual(summary["pool_locked"]["n"], 1)
        self.assertAlmostEqual(
            summary["pool_locked"]["recorded_pnl_sol_same_subset"], rec_pnl
        )
        self.assertAlmostEqual(
            summary["pool_locked"]["pnl_sol"], exp_pnl
        )

    def test_fails_closed_on_foreign_unknown_and_missing_ids(self) -> None:
        entry_ts = BASE + 100
        exit_ts = BASE + 30_100
        trades = [
            _trade_row("M2", BASE, entry_ts, exit_ts, 1.0, 1.0, 0.0),
            _trade_row("M3", BASE, entry_ts, exit_ts, 1.0, 1.0, 0.0),
            _trade_row("M4", BASE, entry_ts, exit_ts, 1.0, 1.0, 0.0),
            _trade_row("M5", BASE, entry_ts, exit_ts, 1.0, 1.0, 0.0),
            _trade_row("M6", BASE, entry_ts, exit_ts, 1.0, 1.0, 0.0),
        ]
        events = [
            _migrate("M2", BASE, "POOL-A"),
            _trade_print("M2", entry_ts, 1.0, "POOL-B"),
            _trade_print("M2", BASE + 1_000, 2.0, "POOL-A"),
            _migrate("M3", BASE, "POOL-A"),
            _trade_print("M3", entry_ts, 1.0, None),
            _trade_print("M3", BASE + 1_000, 2.0, "POOL-A"),
            _migrate("M4", BASE, None),
            _trade_print("M4", entry_ts, 1.0, "POOL-A"),
            _trade_print("M4", BASE + 1_000, 2.0, "POOL-A"),
            _migrate("M5", BASE, "POOL-A"),
            # No print at entry_ts / entry_px.
            _trade_print("M5", entry_ts + 1, 1.0, "POOL-A"),
            # M6 has no migration event at all.
            _trade_print("M6", entry_ts, 1.0, "POOL-A"),
            _trade_print("M6", BASE + 1_000, 2.0, "POOL-A"),
        ]
        details, summary = self._run(events, trades)
        statuses = {d["mint"]: d["status"] for d in details}
        self.assertEqual(
            statuses,
            {
                "M2": "foreign_entry_print",
                "M3": "unknown_entry_print",
                "M4": "missing_migration_pool_id",
                "M5": "missing_entry_print",
                "M6": "missing_migration_event",
            },
        )
        for d in details:
            self.assertFalse(d["pool_locked"])
            self.assertIsNone(d["locked_pnl_sol"])
        self.assertEqual(summary["pool_locked"]["n"], 0)

    def test_validation_mismatch_is_counted_separately(self) -> None:
        entry_ts = BASE + 100
        exit_ts = BASE + 30_100
        # Recorded exit px does not match the replay's unfiltered last print.
        trades = [
            _trade_row("M1", BASE, entry_ts, exit_ts, 1.0, 2.0, 0.0)
        ]
        events = [
            _migrate("M1", BASE, "POOL-A"),
            _trade_print("M1", entry_ts, 1.0, "POOL-A"),
            _trade_print("M1", BASE + 1_000, 3.0, "POOL-A"),
        ]
        details, summary = self._run(events, trades)
        self.assertEqual(details[0]["status"], "pool_locked")
        self.assertFalse(details[0]["validation_matches_recorded_exit"])
        self.assertEqual(summary["validation_mismatches"], 1)

    def test_required_hours_includes_both_sides_of_a_boundary(self) -> None:
        trades = [
            {
                "trigger_ts": BASE + 3_599_500,
                "entry_ts": BASE + 3_599_600,
                "exit_ts": BASE + 3_629_600,
            }
        ]
        hours = required_hours(trades)
        self.assertEqual(len(hours), 2)
        self.assertEqual(hours[1], hours[0] + 1)

    def test_replay_pipeline_fails_closed_on_command_error(self) -> None:
        with self.assertRaises(RuntimeError):
            list(_pipeline_lines([["false"]], [b'"mint":"M1"']))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "2026-12-13_15.jsonl.zst"
            path.write_bytes(b"not a zstd stream")
            trades = [
                _trade_row(
                    "M1", BASE, BASE + 1, BASE + 2, 1.0, 1.0, 0.0
                )
            ]
            with self.assertRaises(RuntimeError):
                remark_from_files(trades, [path])

    def test_load_trades_skips_blank_and_incomplete_rows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "trades.jsonl"
            path.write_text(
                "\n"
                + json.dumps(
                    _trade_row("M1", BASE, BASE + 1, BASE + 2, 1.0, 1.0, 0.0)
                )
                + "\n"
                + json.dumps({"mint": "bad"})
                + "\n",
                encoding="utf-8",
            )
            rows = load_trades(path)
        self.assertEqual(len(rows), 1)


if __name__ == "__main__":
    unittest.main()
