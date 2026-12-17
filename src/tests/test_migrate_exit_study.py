"""Tests for the migrate exit-tail study and its report.

These pin the contract, not a result: the entry is the first qualifying buy
print, the mark is the last print at or before the 60 s deadline, a stop only
sees prints after entry and never after the deadline, and fees/caps match the
lane.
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

from migrate_exit_report import _stats, render  # noqa: E402
from migrate_exit_study import _finalize, _policy_stats, scan_day  # noqa: E402

CANDIDATE = {
    "mint": "m" * 44,
    "pool": "pump-amm",
    "liquidity_sol": 40.0,
    "trigger_ts": 1_000,
    "trigger_px": 1.0,
    "mcap_sol": 500.0,
    "initial_buy": 0.0,
    "token_program": "spl-token-2022",
    "first_print": (1_010, 1.0),
    "first_buy": (1_010, 1.0, 0.5),
}


def _record(**overrides):
    base = {
        "mint": "m" * 44,
        "pool": "pump-amm",
        "liquidity_sol": 40.0,
        "trigger_ts": 1_000,
        "entry_ts": 1_010,
        "entry_px": 1.0,
        "deadline_ts": 61_010,
        "baseline_px": 1.0,
        "horizon_px": {"30": 1.0},
        "horizon_ts": {"30": 61_010},
        "stop_px": {"20": 1.0},
        "stop_ts": {"20": 61_010},
        "stop_hit": {"20": False},
        "prints": 2,
    }
    base.update(overrides)
    return base


class FinalizeTests(unittest.TestCase):
    def test_price_falls_back_to_the_older_field(self) -> None:
        from migrate_exit_study import _price

        self.assertEqual(_price(b'{"priceSol":1.5e-6,"price":1.5e-6}'), 1.5e-6)
        self.assertEqual(_price(b'{"price":2.25e-7}'), 2.25e-7)
        self.assertIsNone(_price(b'{"quotePriceSol":3.0}'))

    def test_entry_is_the_first_qualifying_buy_inside_the_window(self) -> None:
        entry = [(1_020, 1.1, 0.02), (1_030, 1.2, 0.05)]
        prints = [(1_020, 1.1, 1), (1_030, 1.2, 1), (1_040, 1.3, 0)]
        candidate = dict(CANDIDATE)
        record = _finalize(
            candidate,
            prints,
            entry,
            entry_window_ms=5_000,
            horizon_ms=60_000,
            stops=(20.0,),
        )
        assert record is not None
        self.assertEqual(record["entry_ts"], 1_020)
        self.assertEqual(record["entry_px"], 1.1)
        self.assertEqual(record["baseline_px"], 1.3)

    def test_entry_outside_the_window_is_dropped(self) -> None:
        record = _finalize(
            dict(CANDIDATE),
            [(6_500, 1.0, 1)],
            [(6_500, 1.0, 0.02)],
            entry_window_ms=5_000,
            horizon_ms=60_000,
            stops=(20.0,),
        )
        self.assertIsNone(record)

    def test_stop_fires_on_first_print_at_or_below_the_level(self) -> None:
        prints = [(1_010, 1.0, 1), (1_100, 0.9, 0), (1_200, 0.75, 0), (1_300, 2.0, 1)]
        record = _finalize(
            dict(CANDIDATE),
            prints,
            [(1_010, 1.0, 0.02)],
            entry_window_ms=5_000,
            horizon_ms=60_000,
            stops=(20.0,),
        )
        assert record is not None
        self.assertEqual(record["stop_px"]["20"], 0.75)
        self.assertEqual(record["stop_ts"]["20"], 1_200)

    def test_no_stop_hit_falls_back_to_the_horizon_mark(self) -> None:
        prints = [(1_010, 1.0, 1), (1_100, 0.9, 0), (1_200, 1.5, 1)]
        record = _finalize(
            dict(CANDIDATE),
            prints,
            [(1_010, 1.0, 0.02)],
            entry_window_ms=5_000,
            horizon_ms=60_000,
            stops=(20.0,),
        )
        assert record is not None
        self.assertEqual(record["stop_px"]["20"], 1.5)
        self.assertFalse(record["stop_hit"]["20"])

    def test_stop_never_sees_prints_after_the_deadline(self) -> None:
        prints = [(1_010, 1.0, 1), (1_020, 1.1, 1), (61_011, 0.1, 0)]
        record = _finalize(
            dict(CANDIDATE),
            prints,
            [(1_010, 1.0, 0.02)],
            entry_window_ms=5_000,
            horizon_ms=60_000,
            stops=(20.0,),
        )
        assert record is not None
        self.assertEqual(record["baseline_px"], 1.1)
        self.assertEqual(record["stop_px"]["20"], 1.1)


    def test_horizon_prices_use_the_last_print_before_each_target(self) -> None:
        prints = [
            (1_010, 1.0, 1),
            (16_010, 2.0, 1),
            (46_010, 3.0, 1),
            (61_000, 4.0, 1),
        ]
        record = _finalize(
            dict(CANDIDATE),
            prints,
            [(1_010, 1.0, 0.02)],
            entry_window_ms=5_000,
            horizon_ms=60_000,
            stops=(),
            horizons_s=(15.0, 45.0),
        )
        assert record is not None
        self.assertEqual(record["horizon_px"]["15"], 2.0)
        self.assertEqual(record["horizon_px"]["45"], 3.0)
        self.assertEqual(record["baseline_px"], 4.0)
        self.assertEqual(record["horizon_ts"]["45"], 46_010)


    def test_entry_rule_selects_first_buy_or_first_qualifying_buy(self) -> None:
        candidate = dict(CANDIDATE)
        candidate["first_buy"] = (1_010, 1.0, 0.000_05)
        prints = [(1_010, 1.0, 1), (1_200, 1.1, 1), (1_300, 1.2, 1)]
        entry = [(1_200, 1.1, 0.05), (1_300, 1.2, 0.06)]
        first = _finalize(
            dict(candidate),
            prints,
            entry,
            entry_window_ms=5_000,
            horizon_ms=60_000,
            stops=(),
            entry_rule="first",
        )
        assert first is not None
        self.assertEqual(first["entry_ts"], 1_010)
        self.assertEqual(first["entry_px"], 1.0)
        lane = _finalize(
            dict(candidate),
            prints,
            entry,
            entry_window_ms=5_000,
            horizon_ms=60_000,
            stops=(),
            entry_rule="qualifying",
        )
        assert lane is not None
        self.assertEqual(lane["entry_ts"], 1_200)
        self.assertEqual(lane["entry_px"], 1.1)


class StatsTests(unittest.TestCase):
    def test_fee_and_cap_match_the_lane(self) -> None:
        records = [
            _record(entry_px=1.0, baseline_px=1.0),
            _record(entry_px=1.0, baseline_px=1_000.0),
            _record(entry_px=1.0, baseline_px=0.0),
        ]
        stats = _policy_stats(records, fee=0.0125, notional_sol=0.1, key="baseline")
        self.assertEqual(stats["n"], 3)
        # 0 % net of fees, +999 % cap, and -100 %.
        flat = 0.1 * ((0.9875 / 1.0125) - 1.0)
        capped = 0.1 * ((1.0 + 9.99) * 0.9875 / 1.0125 - 1.0)
        expected = flat + capped - 0.1
        self.assertAlmostEqual(stats["pnl_sol"], expected)

    def test_report_stats_count_stop_fires(self) -> None:
        records = [
            _record(stop_px={"20": 0.7}, stop_ts={"20": 2_000}, stop_hit={"20": True}),
            _record(stop_px={"20": 1.0}, stop_ts={"20": 2_000}, stop_hit={"20": True}),
        ]
        stats = _stats(records, key="20", fee=0.0, notional_sol=0.1)
        self.assertEqual(stats["fired"], 2)

    def test_report_renders_markdown(self) -> None:
        config = {
            "days": ["2026-11-21"],
            "min_liquidity_sol": 30.0,
            "entry_window_ms": 5_000,
            "min_notional_sol": 0.01,
            "fee": 0.0125,
            "notional_sol": 0.1,
            "stops_pct": [20.0],
        }
        text = render(config, [_record()])
        self.assertIn("| baseline |", text)
        self.assertIn("| stop20 |", text)

    def test_report_header_names_the_entry_rule_used(self) -> None:
        config = {
            "days": ["2026-11-21"],
            "min_liquidity_sol": 30.0,
            "entry_window_ms": 5_000,
            "min_notional_sol": 0.01,
            "entry_rule": "first",
            "fee": 0.0125,
            "notional_sol": 0.1,
            "stops_pct": [],
            "horizons_s": [30.0],
        }
        text = render(config, [_record()])
        self.assertIn("first buy print", text)
        self.assertIn("| h30 |", text)


class ScanPoolLockTests(unittest.TestCase):
    def test_scan_day_uses_only_the_selected_pool_prints(self) -> None:
        import zstandard

        mint = "m" * 44
        base = 1_700_000_000_000
        events = [
            {
                "action": "migrate",
                "mint": mint,
                "timestamp": base,
                "quoteInPool": 40.0,
                "quoteMint": "So11111111111111111111111111111111111111112",
                "pool": "pump-amm",
                "poolId": "POOL-A",
                "priceSol": 1.0,
            },
            {
                "action": "buy",
                "mint": mint,
                "timestamp": base + 10,
                "priceSol": 1.0,
                "quoteAmount": 0.5,
                "quoteMint": "So11111111111111111111111111111111111111112",
                "poolId": "POOL-A",
            },
            {
                "action": "buy",
                "mint": mint,
                "timestamp": base + 20,
                "priceSol": 9.0,
                "quoteAmount": 5.0,
                "quoteMint": "So11111111111111111111111111111111111111112",
                "poolId": "POOL-B",
            },
            {
                "action": "buy",
                "mint": mint,
                "timestamp": base + 30,
                "priceSol": 2.0,
                "quoteAmount": 0.5,
                "quoteMint": "So11111111111111111111111111111111111111112",
                "poolId": "POOL-A",
            },
            {
                "action": "sell",
                "mint": mint,
                "timestamp": base + 40,
                "priceSol": 3.0,
                "quoteAmount": 0.5,
                "quoteMint": "So11111111111111111111111111111111111111112",
            },
            {
                "action": "buy",
                "mint": mint,
                "timestamp": base + 8_000,
                "priceSol": 4.0,
                "quoteAmount": 0.5,
                "quoteMint": "So11111111111111111111111111111111111111112",
                "poolId": "POOL-A",
            },
        ]
        with tempfile.TemporaryDirectory() as tmp:
            day = Path(tmp) / "2026-11-22"
            day.mkdir()
            payload = (
                "\n".join(json.dumps(e, separators=(",", ":")) for e in events)
                + "\n"
            ).encode()
            with (day / "00.jsonl.zst").open("wb") as fh:
                with zstandard.ZstdCompressor().stream_writer(fh) as writer:
                    writer.write(payload)
            records, meta = scan_day(
                "2026-11-22",
                min_liquidity_sol=30.0,
                entry_window_ms=5_000,
                horizon_ms=1_000,
                min_notional_sol=0.01,
                stops=(20.0,),
                replay_root=Path(tmp),
            )
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["pool_id"], "POOL-A")
        self.assertEqual(records[0]["entry_px"], 1.0)
        self.assertEqual(records[0]["baseline_px"], 2.0)
        self.assertEqual(meta["rejects"]["foreign_pool_print"], 1)
        self.assertEqual(meta["rejects"]["unknown_pool_print"], 1)

    def test_scan_day_fails_closed_without_migration_pool_id(self) -> None:
        import zstandard

        mint = "m" * 44
        base = 1_700_000_000_000
        events = [
            {
                "action": "migrate",
                "mint": mint,
                "timestamp": base,
                "quoteInPool": 40.0,
                "quoteMint": "So11111111111111111111111111111111111111112",
                "pool": "pump-amm",
                "priceSol": 1.0,
            },
            {
                "action": "buy",
                "mint": mint,
                "timestamp": base + 10,
                "priceSol": 1.0,
                "quoteAmount": 0.5,
                "quoteMint": "So11111111111111111111111111111111111111112",
            },
        ]
        with tempfile.TemporaryDirectory() as tmp:
            day = Path(tmp) / "2026-11-22"
            day.mkdir()
            payload = (
                "\n".join(json.dumps(e, separators=(",", ":")) for e in events)
                + "\n"
            ).encode()
            with (day / "00.jsonl.zst").open("wb") as fh:
                with zstandard.ZstdCompressor().stream_writer(fh) as writer:
                    writer.write(payload)
            records, meta = scan_day(
                "2026-11-22",
                min_liquidity_sol=30.0,
                entry_window_ms=5_000,
                horizon_ms=1_000,
                min_notional_sol=0.01,
                stops=(20.0,),
                replay_root=Path(tmp),
            )
        self.assertEqual(records, [])
        self.assertEqual(meta["rejects"]["missing_pool_id"], 1)


if __name__ == "__main__":
    unittest.main()
