"""Tests for the L1 (+2 s vs +15 s first-probe) replay counterfactual."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from first_probe_counterfactual import (  # noqa: E402
    OVERLAY_PER_SIDE,
    MintPath,
    Swap,
    _arm_return,
    _binom_two_sided,
    _hour_of,
    _next_hour,
    evaluate,
    load_cohort,
)

ENTRY = 1_795_829_317_231


def make_path(mint: str = "M", *, swaps: list[Swap] | None = None, ret: float = 0.2) -> MintPath:
    return MintPath(
        mint=mint,
        entry_ts_ms=ENTRY,
        exit_ts_ms=ENTRY + 300_000,
        notional_sol=0.1,
        tokens=2_500_000.0,
        recorded_return=ret,
        swaps=swaps or [],
        pool="pump-amm",
    )


def healthy_swap(ts_ms: int, quote_reserve: float = 40.0) -> Swap:
    return Swap(ts_ms=ts_ms, token_reserve=1_000_000_000.0, quote_reserve=quote_reserve, fee_rate=0.003)


class StateTests(unittest.TestCase):
    def test_uses_last_swap_at_or_before_probe(self) -> None:
        path = make_path(swaps=[healthy_swap(ENTRY + 1_000, 10.0), healthy_swap(ENTRY + 3_000, 40.0)])
        state = path.state_at(ENTRY + 2_000)
        self.assertIsNotNone(state)
        self.assertEqual(state.quote_reserve, 10.0)

    def test_stale_snapshot_is_not_a_quote(self) -> None:
        path = make_path(swaps=[healthy_swap(ENTRY - 500_000)])
        self.assertIsNone(path.state_at(ENTRY + 2_000))

    def test_no_swap_before_probe(self) -> None:
        path = make_path(swaps=[healthy_swap(ENTRY + 5_000)])
        self.assertIsNone(path.state_at(ENTRY + 2_000))

    def test_sell_quote_is_positive_and_below_spot(self) -> None:
        path = make_path(swaps=[healthy_swap(ENTRY + 1_000)])
        proceeds = path.sell_at(ENTRY + 2_000)
        self.assertIsNotNone(proceeds)
        spot = 40.0 / 1_000_000_000.0 * path.tokens
        self.assertGreater(proceeds, 0.0)
        self.assertLess(proceeds, spot)  # impact + fee

    def test_emptied_pool_cannot_absorb_position(self) -> None:
        swap = Swap(ts_ms=ENTRY + 1_000, token_reserve=10.0, quote_reserve=1e-6, fee_rate=0.003)
        path = make_path(swaps=[swap])
        self.assertIsNone(path.sell_at(ENTRY + 2_000))


class ArmReturnTests(unittest.TestCase):
    def test_missing_quote_is_not_evidence(self) -> None:
        # a missing replay quote is a coverage gap -> keep the recorded outcome
        self.assertEqual(_arm_return(None, 0.10125, 0.5), 0.5)

    def test_dust_is_unsellable(self) -> None:
        got = _arm_return(1e-6, 0.10125, 0.5)
        self.assertAlmostEqual(got, 1e-6 * (1 - OVERLAY_PER_SIDE) / 0.10125 - 1.0)

    def test_sellable_keeps_recorded_outcome(self) -> None:
        self.assertEqual(_arm_return(0.2, 0.10125, 0.37), 0.37)


class BinomialTests(unittest.TestCase):
    def test_no_discordant_pairs_is_one(self) -> None:
        self.assertEqual(_binom_two_sided(0, 0), 1.0)

    def test_symmetric_and_bounded(self) -> None:
        p = _binom_two_sided(2, 10)
        self.assertGreater(p, 0.0)
        self.assertLessEqual(p, 1.0)
        self.assertAlmostEqual(p, _binom_two_sided(8, 10), places=12)

    def test_all_one_way_is_small(self) -> None:
        self.assertLess(_binom_two_sided(0, 10), 0.01)


class HourTests(unittest.TestCase):
    def test_next_hour_rolls_over(self) -> None:
        self.assertEqual(_hour_of(0), "1970/01/01/00")
        self.assertEqual(_next_hour("2026/12/31/23"), "2027/01/01/00")


class EvaluateTests(unittest.TestCase):
    def test_measured_and_strict_both_reported(self) -> None:
        early = make_path(
            "A", swaps=[Swap(ts_ms=ENTRY + 1_000, token_reserve=1e12, quote_reserve=40.0, fee_rate=0.003)]
        )
        report = evaluate([early], {})
        primary = report["primary"]
        self.assertEqual(primary["measured"]["early_n"], 1)
        self.assertEqual(primary["measured"]["early_unsellable"], 1)
        self.assertEqual(primary["strict"]["early_n"], 1)
        self.assertEqual(primary["strict"]["early_unsellable"], 1)
        self.assertIn("why_both", primary["definitions"])

    def test_no_quote_is_measured_not_unsellable_for_the_arm(self) -> None:
        report = evaluate([make_path("A")], {})
        primary = report["primary"]
        self.assertEqual(primary["strict"]["early_unsellable"], 1)
        self.assertEqual(primary["measured"]["early_unsellable"], 0)
        self.assertEqual(primary["measured"]["early_n"], 1)

    def test_paired_measures_only_discordant_pairs(self) -> None:
        both_ok = make_path("B", swaps=[healthy_swap(ENTRY + 1_000)])
        report = evaluate([both_ok], {})
        self.assertEqual(report["primary"]["measured"]["paired"]["both_unsellable"], 0)

    def test_coverage_counts(self) -> None:
        path = make_path("A", swaps=[healthy_swap(ENTRY + 1_000)])
        report = evaluate([path], {})
        self.assertEqual(report["coverage"]["mints_with_early_quote"], 1)
        self.assertEqual(report["coverage"]["mints_with_late_quote"], 1)

    def test_empty_cohort(self) -> None:
        report = evaluate([], {})
        self.assertEqual(report["n"], 0)
        self.assertIsNone(report["primary"]["measured"]["early_unsellable_rate"])

    def test_probe_not_applicable_after_exit(self) -> None:
        path = make_path("A", swaps=[healthy_swap(ENTRY + 1_000)])
        path.exit_ts_ms = ENTRY + 5_000  # closed before the +15 s probe
        report = evaluate([path], {})
        self.assertEqual(report["n"], 1)
        self.assertEqual(report["coverage"]["mints_with_early_quote"], 1)
        # +15 s arm has no probe, so it is excluded from the rate denominator
        self.assertIsNone(report["primary"]["measured"]["late_wilson"])
        self.assertEqual(report["day_split"]["2026-11-28"]["late_n"], 0)
        self.assertEqual(report["day_split"]["2026-11-28"]["early_n"], 1)
        # and the arm keeps the recorded outcome
        self.assertEqual(report["secondary"]["mean_late_return"], 0.2)

    def test_validation_agreement(self) -> None:
        path = make_path("A", swaps=[healthy_swap(ENTRY + 1_000)])
        proceeds = path.sell_at(ENTRY + 15_000)
        path.recorded_first_probe = {"out_amount": int(round(proceeds * 1e9))}
        report = evaluate([path], {})
        self.assertEqual(report["validation"]["n"], 1)
        self.assertAlmostEqual(report["validation"]["share_within_5pct"], 1.0)


class LoadCohortTests(unittest.TestCase):
    def test_parses_recorded_probe_and_dedupes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = root / "live_20260101_000000"
            run.mkdir()
            evidence = json.dumps([{"out_amount": 103319228, "status": "ok"}])
            rows = [
                {
                    "mint": "A",
                    "rule": "lane",
                    "entry_ts_ms": 2_000,
                    "return_pct": 0.1,
                    "notional_sol": 0.1,
                    "size": 100.0,
                    "quote_guard_evidence": evidence,
                },
                {"mint": "A", "rule": "lane", "entry_ts_ms": 1_000, "return_pct": 0.2, "notional_sol": 0.1, "size": 50.0},
                {"mint": "B", "rule": "other", "entry_ts_ms": 1_000, "return_pct": 0.3},
            ]
            (run / "trades.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
            cohort = load_cohort(str(root / "live_*"), "lane")
            self.assertEqual([p.mint for p in cohort], ["A"])
            self.assertEqual(cohort[0].tokens, 50.0)  # earliest row kept
            self.assertIsNone(cohort[0].recorded_first_probe)

    def test_derives_tokens_from_price(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = root / "live_20260101_000000"
            run.mkdir()
            row = {
                "mint": "A",
                "rule": "lane",
                "entry_ts_ms": 1_000,
                "return_pct": 0.1,
                "notional_sol": 0.1,
                "entry_price_sol": 0.001,
            }
            (run / "trades.jsonl").write_text(json.dumps(row) + "\n")
            cohort = load_cohort(str(root / "live_*"), "lane")
            self.assertAlmostEqual(cohort[0].tokens, 100.0)


if __name__ == "__main__":
    unittest.main()
