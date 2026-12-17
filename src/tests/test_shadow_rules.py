"""Tests for the same-parent-stream counterfactual shadow ledger."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from shadow_rules import record_shadows  # noqa: E402
from stream_migrate_lane import trade_return  # noqa: E402


def _trade(mint: str, entry_px: float, exit_px: float) -> dict:
    ret, pnl = trade_return(
        entry_px, exit_px, fee=0.0125, notional_sol=0.2
    )
    return {
        "mint": mint,
        "entry_ts": 1000,
        "exit_ts": 31000,
        "entry_px": entry_px,
        "exit_px": exit_px,
        "return_pct": ret,
        "pnl_sol": pnl,
        "exit_reason": "horizon",
    }


class ShadowRuleTests(unittest.TestCase):
    def test_shadows_are_linked_to_same_parent_stream(self) -> None:
        trades = [
            _trade("M1", 1.0, 2.0),
            _trade("M2", 1.0, 0.5),
            _trade("M3", 1.0, 1.1),
        ]
        marks = [
            {
                "mint": "M1",
                "entry_ts": 1000,
                "entry_px": 1.0,
                "min_px": 0.9,
                "max_px": 1.5,
                "marks": [[1000, 1.0], [1100, 1.5], [1200, 1.2]],
            },
            {
                "mint": "M2",
                "entry_ts": 1000,
                "entry_px": 1.0,
                "min_px": 0.7,
                "max_px": 1.0,
                "min_ret": -0.3,
            },
        ]
        rows, summary = record_shadows(
            trades,
            marks,
            parent_stream_id="parent-1",
            stops=(0.25,),
            ratchets=((0.25, 0.20),),
        )
        self.assertTrue(all(r["same_parent_stream"] for r in rows))
        self.assertTrue(all(not r["independent_sample"] for r in rows))
        self.assertTrue(all(not r["promotion_eligible"] for r in rows))
        self.assertEqual({r["parent_stream_id"] for r in rows}, {"parent-1"})
        self.assertTrue(summary["same_parent_stream"])
        self.assertFalse(summary["independent_sample"])
        self.assertTrue(summary["dependent_samples"])
        self.assertFalse(summary["promotion_eligible"])

        by_rule: dict[str, list[dict]] = {}
        for row in rows:
            by_rule.setdefault(row["rule"], []).append(row)
        self.assertEqual(len(by_rule["horizon_parent_baseline"]), 3)
        baseline_summary = summary["rules"]["horizon_parent_baseline"]
        self.assertEqual(baseline_summary["n_evaluated"], 3)
        self.assertAlmostEqual(
            baseline_summary["shadow_pnl_sol"],
            sum(t["pnl_sol"] for t in trades),
        )

        stops = {
            r["parent_trade_key"]: r for r in by_rule["hard_stop"]
        }
        # M1 ordered path never touches -25 %: parent exit is kept.
        m1 = stops["M1|1000"]
        self.assertEqual(m1["status"], "evaluated")
        self.assertEqual(m1["exit_reason"], "horizon")
        self.assertAlmostEqual(m1["shadow_pnl_sol"], trades[0]["pnl_sol"])
        # M2 has no ordered path; min_ret bounds a stop at the threshold.
        m2 = stops["M2|1000"]
        self.assertEqual(m2["status"], "evaluated")
        self.assertEqual(m2["exit_reason"], "stop")
        self.assertEqual(m2["exit_px"], 0.75)
        self.assertEqual(
            m2["detail"]["exit_price_source"],
            "threshold_bound_from_min_ret",
        )
        _, expected = trade_return(
            1.0, 0.75, fee=0.0125, notional_sol=0.2
        )
        self.assertAlmostEqual(m2["shadow_pnl_sol"], expected)
        # M3 has no marks row at all.
        self.assertEqual(stops["M3|1000"]["status"], "unavailable_missing_mark")

        ratchets = {r["parent_trade_key"]: r for r in by_rule["ratchet"]}
        m1r = ratchets["M1|1000"]
        self.assertEqual(m1r["status"], "evaluated")
        self.assertEqual(m1r["exit_reason"], "ratchet")
        self.assertEqual(m1r["exit_px"], 1.2)
        self.assertTrue(m1r["detail"]["activated"])
        self.assertEqual(
            ratchets["M2|1000"]["status"],
            "unavailable_needs_ordered_mark_path",
        )
        self.assertEqual(
            ratchets["M3|1000"]["status"],
            "unavailable_needs_ordered_mark_path",
        )

        stop_summary = summary["rules"]["hard_stop:stop_pct=0.25"]
        self.assertEqual(stop_summary["n_rows"], 3)
        self.assertEqual(stop_summary["n_evaluated"], 2)
        self.assertEqual(
            stop_summary["status_counts"],
            {"evaluated": 2, "unavailable_missing_mark": 1},
        )
        self.assertIn("not an independent sample", summary["warning"])

    def test_delta_vs_parent_is_reported_only_on_evaluated_rows(self) -> None:
        trades = [_trade("M1", 1.0, 2.0)]
        marks = [
            {
                "mint": "M1",
                "entry_ts": 1000,
                "min_px": 0.5,
                "min_ret": -0.5,
            }
        ]
        rows, summary = record_shadows(
            trades,
            marks,
            parent_stream_id="p",
            stops=(0.25,),
            ratchets=(),
        )
        stop = next(r for r in rows if r["rule"] == "hard_stop")
        self.assertEqual(stop["exit_reason"], "stop")
        self.assertLess(stop["delta_vs_parent_sol"], 0.0)
        block = summary["rules"]["hard_stop:stop_pct=0.25"]
        self.assertAlmostEqual(
            block["delta_vs_parent_sol"], stop["delta_vs_parent_sol"]
        )


if __name__ == "__main__":
    unittest.main()
