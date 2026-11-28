"""Tests for the losing-token review tool."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from losing_token_review import (  # noqa: E402
    MECHANISM_DEV,
    MECHANISM_NO_EARLY,
    losing_from_labels,
    review_row,
    run,
)


def row(mint: str, return_pct: float, dev_labels=(), no_early: bool = False) -> dict:
    wallets = [{"wallet": w, "labels": labels, "confidence": "high", "note": "n"} for w, labels in dev_labels]
    return {
        "mint": mint, "day": "2026-11-27", "return_pct": return_pct, "pnl_sol": 0.0,
        "creator": dev_labels[0][0] if dev_labels else None, "launcher": dev_labels[0][0] if dev_labels else None,
        "pool_seeder": dev_labels[0][0] if dev_labels else None, "creation_in_window": True,
        "dev_wallets": wallets, "early_sellers_15s": [], "early_sellers_60s": [],
        "funded_recipients": [], "insider_transfer_recipients": [],
        "no_early_distribution": no_early, "possible_lp_pull": False, "confidence": "high",
        "mechanism": "",
    }


class LosingTokenTests(unittest.TestCase):
    def test_losing_are_catastrophic(self) -> None:
        rows = [row("A", -0.98), row("B", -0.5), row("C", -0.99)]
        losing = losing_from_labels(rows)
        self.assertEqual({r["mint"] for r in losing}, {"A", "C"})

    def test_review_marks_mechanism_dev(self) -> None:
        losing = losing_from_labels([row("A", -0.98, dev_labels=[("W1", ("creator", "launcher", "pool_seeder"))])])
        self.assertTrue(losing)
        review = review_row(losing[0])
        self.assertEqual(review["mint"], "A")
        self.assertEqual(review["mechanism"], MECHANISM_DEV)
        self.assertEqual(review["confidence"], "high")

    def test_review_marks_mechanism_no_early(self) -> None:
        losing = losing_from_labels([row("A", -0.98, no_early=True)])
        self.assertTrue(losing)
        review = review_row(losing[0])
        self.assertTrue(review["no_early_distribution"])
        self.assertEqual(review["mechanism"], MECHANISM_NO_EARLY)

    def test_run_round_trip_writes_review(self) -> None:
        import os

        with tempfile.TemporaryDirectory() as tmp:
            labels_path = Path(tmp) / "labels.jsonl"
            labels_path.write_text(
                json.dumps(row("A", -0.98, dev_labels=[("W1", ("creator",))])) + "\n"
            )
            out = Path(tmp) / "out"
            result = run(str(labels_path), out)
            self.assertIn("losing_tokens", result)
            self.assertTrue((out / "review.jsonl").exists())
            self.assertTrue((out / "summary.md").exists())
            self.assertEqual(os.path.exists(str(out / "replay_")), False)

    def test_summary_counts(self) -> None:
        reviews = [
            review_row(row("A", -0.98, dev_labels=[("W1", ("creator",))])),
            review_row(row("B", -0.99, no_early=True)),
            review_row(row("C", -0.5, dev_labels=[("W2", ("creator",))])),
        ]
        from losing_token_review import build_summary

        summary = build_summary(reviews)
        self.assertEqual(summary["losing_tokens"], 2)
        self.assertEqual(summary["with_dev_involvement"], 1)
        self.assertEqual(summary["no_early_distribution"], 1)
        self.assertEqual(summary["early_only"], 0)


if __name__ == "__main__":
    unittest.main()
