"""Tests for the pool-fee audit (constant-product fee from reserve deltas)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from pool_fee_audit import (  # noqa: E402
    MintSample,
    _hour_of,
    _median,
    _quantile,
    load_lane_trades,
    measure_fee,
    summarise,
)


def _buy(prev_q: float, prev_t: float, amount: float, fee: float) -> dict:
    """Build a buy event whose reserves follow a constant-product pool."""
    t0 = prev_t * amount / (prev_q + amount)
    tokens = t0 * (1.0 - fee)
    return {
        "action": "buy",
        "quoteAmount": amount,
        "tokenAmount": tokens,
        "quoteInPool": prev_q + amount,
        "tokensInPool": prev_t - tokens,
    }


def _sell(prev_q: float, prev_t: float, tokens: float, fee: float) -> dict:
    q0 = prev_q * tokens / (prev_t + tokens)
    amount = q0 * (1.0 - fee)
    return {
        "action": "sell",
        "quoteAmount": amount,
        "tokenAmount": tokens,
        "quoteInPool": prev_q - amount,
        "tokensInPool": prev_t + tokens,
    }


class MeasureFeeTests(unittest.TestCase):
    def test_buy_recovers_pool_fee(self) -> None:
        for fee in (0.003, 0.0125, 0.0055):
            obj = _buy(718.0, 1_000_000_000.0, 1.0, fee)
            got = measure_fee(718.0, 1_000_000_000.0, obj)
            self.assertIsNotNone(got)
            self.assertAlmostEqual(got, fee, places=6)

    def test_sell_recovers_pool_fee(self) -> None:
        for fee in (0.003, 0.0125):
            obj = _sell(718.0, 1_000_000_000.0, 1_000_000.0, fee)
            got = measure_fee(718.0, 1_000_000_000.0, obj)
            self.assertIsNotNone(got)
            self.assertAlmostEqual(got, fee, places=6)

    def test_zero_fee_is_rejected(self) -> None:
        # fee == 0 is outside the accepted band (a real pump-amm fee is > 0)
        obj = _buy(718.0, 1_000_000_000.0, 1.0, 0.0)
        self.assertIsNone(measure_fee(718.0, 1_000_000_000.0, obj))

    def test_aggregate_leg_is_skipped(self) -> None:
        obj = _buy(718.0, 1_000_000_000.0, 1.0, 0.003)
        # a routed/aggregate trade moves the reserves by more than this leg
        obj["quoteInPool"] += 0.5
        self.assertIsNone(measure_fee(718.0, 1_000_000_000.0, obj))

    def test_missing_or_zero_reserves(self) -> None:
        obj = _buy(718.0, 1_000_000_000.0, 1.0, 0.003)
        self.assertIsNone(measure_fee(0.0, 1_000_000_000.0, obj))
        self.assertIsNone(measure_fee(718.0, 0.0, obj))
        self.assertIsNone(measure_fee(718.0, 1_000_000_000.0, {"action": "transfer"}))

    def test_absurd_fee_is_rejected(self) -> None:
        obj = _buy(718.0, 1_000_000_000.0, 1.0, 0.003)
        obj["tokenAmount"] = obj["tokenAmount"] * 0.5  # implies a 50 % fee
        self.assertIsNone(measure_fee(718.0, 1_000_000_000.0, obj))


class StatsTests(unittest.TestCase):
    def test_median_even_and_odd(self) -> None:
        self.assertEqual(_median([3.0, 1.0, 2.0]), 2.0)
        self.assertEqual(_median([1.0, 2.0, 3.0, 4.0]), 2.5)
        self.assertIsNone(_median([]))

    def test_quantile_bounds(self) -> None:
        values = [float(i) for i in range(101)]
        self.assertEqual(_quantile(values, 0.0), 0.0)
        self.assertEqual(_quantile(values, 1.0), 100.0)
        self.assertIsNone(_quantile([], 0.5))

    def test_hour_of_utc(self) -> None:
        self.assertEqual(_hour_of(0), "1970/01/01/00")


class LoadTests(unittest.TestCase):
    def test_load_lane_trades_filters_rule_and_dedupes_mint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = root / "live_20260101_000000"
            run.mkdir()
            rows = [
                {"mint": "A", "rule": "lane", "entry_ts_ms": 2_000, "return_pct": 0.1},
                {"mint": "A", "rule": "lane", "entry_ts_ms": 1_000, "return_pct": 0.2},
                {"mint": "B", "rule": "other", "entry_ts_ms": 1_000, "return_pct": 0.3},
                {"mint": "C", "rule": "lane", "entry_ts_ms": 3_000, "return_pct": 0.4},
            ]
            (run / "trades.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
            out = load_lane_trades(str(root / "live_*"), "lane")
            self.assertEqual([r["mint"] for r in out], ["A", "C"])
            self.assertEqual(out[0]["entry_ts_ms"], 1_000)  # earliest entry kept

    def test_load_lane_trades_uses_meta_rule_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = root / "live_20260101_000000"
            run.mkdir()
            (run / "meta.json").write_text(json.dumps({"rule": "lane"}))
            (run / "trades.jsonl").write_text(
                json.dumps({"mint": "A", "entry_ts_ms": 1_000, "return_pct": 0.1}) + "\n"
            )
            out = load_lane_trades(str(root / "live_*"), "lane")
            self.assertEqual(len(out), 1)


class SummariseTests(unittest.TestCase):
    def test_summary_agrees_with_label_and_reports_coverage(self) -> None:
        s = MintSample(mint="A", entry_ts_ms=1, exit_ts_ms=2)
        s.pool = "pump-amm"
        s.label_rates[0.003] = 5
        s.fees = [0.003, 0.003, 0.003]
        s.priority_fees = [5e-06, 1e-05]
        s.events = 6
        s.swaps = 3
        report = summarise({"A": s}, {"2026/01/01/00": {"mints": 1}})
        self.assertEqual(report["coverage"]["mints_with_measured_fee"], 1)
        self.assertEqual(report["label_vs_measured"]["agreement_rate"], 1.0)
        self.assertAlmostEqual(report["measured_fee_per_mint"]["median"], 0.003)
        self.assertEqual(report["priority_fee_sol"]["n"], 2)

    def test_empty_samples_do_not_crash(self) -> None:
        report = summarise({}, {})
        self.assertEqual(report["coverage"]["mints"], 0)
        self.assertIsNone(report["measured_fee_pooled"]["median"])
        self.assertIsNone(report["label_vs_measured"]["agreement_rate"])


if __name__ == "__main__":
    unittest.main()
