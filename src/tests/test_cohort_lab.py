"""Tests for the cohort lab.

Cohorts are how a one-socket lane evaluates a rule change; these pin the
predicates (a pre-recording row is in neither first_attempt nor retry), the
window filter, the bootstrap CI, and the pre-registered firstquote bar.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import cohort_lab  # noqa: E402


def _trade(
    pnl: float,
    *,
    entry_ts: int = 1_000,
    attempts: int | None = 1,
    fallback: bool | None = False,
) -> dict:
    row: dict = {"pnl_sol": pnl, "return_pct": pnl, "entry_ts": entry_ts}
    if attempts is not None:
        row["entry_quote_attempts"] = attempts
    if fallback is not None:
        row["entry_impact_fallback"] = fallback
    return row


class CohortLabTests(unittest.TestCase):
    def test_summarize_basic_stats(self) -> None:
        stats = cohort_lab.summarize([0.02, -0.01, 0.03, -0.02])
        self.assertEqual(stats["n"], 4)
        self.assertAlmostEqual(stats["total_sol"], 0.02)
        self.assertAlmostEqual(stats["mean_sol"], 0.005)
        self.assertAlmostEqual(stats["median_sol"], 0.005)
        self.assertAlmostEqual(stats["win_rate"], 0.5)
        self.assertAlmostEqual(stats["profit_factor"], 0.05 / 0.03)
        self.assertLessEqual(stats["mean_ci_low"], stats["mean_sol"])
        self.assertGreaterEqual(stats["mean_ci_high"], stats["mean_sol"])

    def test_summarize_empty_is_none(self) -> None:
        stats = cohort_lab.summarize([])
        self.assertEqual(stats["n"], 0)
        self.assertIsNone(stats["mean_sol"])
        self.assertIsNone(stats["mean_ci_low"])

    def test_bootstrap_is_deterministic_and_brackets(self) -> None:
        values = [0.05, -0.01, 0.02, -0.03, 0.01, 0.0]
        first = cohort_lab.bootstrap_means(values)
        second = cohort_lab.bootstrap_means(values)
        self.assertEqual(first, second)
        self.assertLess(first[0], sum(values) / len(values))
        self.assertGreater(first[1], sum(values) / len(values))
        self.assertEqual(cohort_lab.bootstrap_means([0.01]), (0.01, 0.01))

    def test_first_attempt_and_retry_exclude_unrecorded_rows(self) -> None:
        rows = [
            _trade(0.01, attempts=1),
            _trade(-0.02, attempts=3),
            _trade(0.05, attempts=None),
        ]
        kept, skipped = cohort_lab.split(rows, "first_attempt")
        self.assertEqual(len(kept), 1)
        self.assertEqual(len(skipped), 2)
        kept, skipped = cohort_lab.split(rows, "retry")
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["pnl_sol"], -0.02)
        self.assertEqual(len(skipped), 2)

    def test_impact_fallback_split(self) -> None:
        rows = [_trade(0.01, fallback=True), _trade(-0.01, fallback=False)]
        kept, skipped = cohort_lab.split(rows, "impact_fallback")
        self.assertEqual(kept[0]["pnl_sol"], 0.01)
        self.assertEqual(skipped[0]["pnl_sol"], -0.01)

    def test_window_filter_uses_entry_ts(self) -> None:
        anchor = cohort_lab.parse_utc("2026-12-14T14:18Z")
        rows = [
            _trade(0.01, entry_ts=anchor - 1),
            _trade(0.02, entry_ts=anchor),
            _trade(0.03, entry_ts=anchor + 1000),
        ]
        window = cohort_lab.in_window(
            rows, anchor_ms=anchor, until_ms=anchor + 1000
        )
        self.assertEqual([row["pnl_sol"] for row in window], [0.02])

    def test_firstquote_bar_reads_the_skipped_side(self) -> None:
        # Retry cohort loses: adopt. The kept side is irrelevant to the bar.
        rows = [_trade(0.02, attempts=1)] + [
            _trade(-0.01, attempts=2) for _ in range(5)
        ]
        result = cohort_lab.evaluate(rows, ["first_attempt"])[0]
        verdict = cohort_lab.firstquote_decision(result, min_n=5)
        self.assertEqual(verdict["n_retry"], 5)
        self.assertEqual(verdict["min_n"], 5)
        self.assertEqual(verdict["verdict"], "adopt")

    def test_firstquote_bar_is_not_yet_below_the_window(self) -> None:
        """Five retries cannot decide a 100-retry window, however they look."""
        rows = [_trade(0.02, attempts=1)] + [
            _trade(-0.01, attempts=2) for _ in range(5)
        ]
        result = cohort_lab.evaluate(rows, ["first_attempt"])[0]
        verdict = cohort_lab.firstquote_decision(result)
        self.assertEqual(verdict["verdict"], "not yet")

    def test_firstquote_bar_shelves_when_ci_spans_zero(self) -> None:
        rows = [
            _trade(0.02, attempts=1),
            _trade(-0.02, attempts=2),
            _trade(0.02, attempts=2),
        ]
        result = cohort_lab.evaluate(rows, ["first_attempt"])[0]
        self.assertEqual(
            cohort_lab.firstquote_decision(result, min_n=2)["verdict"],
            "shelve",
        )

    def test_firstquote_bar_at_cap_is_inconclusive_on_a_ci_spanning_zero(
        self,
    ) -> None:
        """§4 contingency: at the cap a short window reads inconclusive."""
        rows = [
            _trade(0.02, attempts=1),
            _trade(-0.02, attempts=2),
            _trade(0.02, attempts=2),
        ]
        result = cohort_lab.evaluate(rows, ["first_attempt"])[0]
        verdict = cohort_lab.firstquote_decision(
            result, min_n=100, at_cap=True
        )
        self.assertTrue(verdict["at_cap"])
        self.assertEqual(verdict["verdict"], "inconclusive")

    def test_firstquote_bar_inconclusive_without_retries(self) -> None:
        rows = [_trade(0.02, attempts=1)]
        result = cohort_lab.evaluate(rows, ["first_attempt"])[0]
        self.assertEqual(
            cohort_lab.firstquote_decision(result)["verdict"], "inconclusive"
        )

    def test_markdown_contains_both_sides(self) -> None:
        rows = [_trade(0.01, attempts=1), _trade(-0.01, attempts=2)]
        results = cohort_lab.evaluate(rows, ["first_attempt"])
        markdown = cohort_lab.format_markdown(
            results, window_rows=len(rows), decision=True
        )
        self.assertIn("`first_attempt`", markdown)
        self.assertIn("| kept |", markdown)
        self.assertIn("| skipped |", markdown)
        self.assertIn("pre-registered firstquote bar", markdown)

    def test_decision_is_not_printed_for_other_cohorts(self) -> None:
        """Only the pre-registered cohort gets a verdict line."""
        rows = [_trade(0.01, attempts=1), _trade(-0.01, attempts=2)]
        results = cohort_lab.evaluate(rows, ["retry"])
        markdown = cohort_lab.format_markdown(
            results, window_rows=len(rows), decision=True
        )
        self.assertNotIn("pre-registered firstquote bar", markdown)


if __name__ == "__main__":
    unittest.main()
