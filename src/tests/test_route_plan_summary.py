"""Tests for the compact Jupiter route-plan capture.

Pins that the lane records *where* a quote routed (venue, pool, per-hop amounts)
so the cheap-entry-route question in docs/ENTRY_ROUTE_GAP.md can be answered
from the next sample. The helper is read-only: it never changes a quote.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from stream_migrate_lane import route_plan_summary  # noqa: E402


class RoutePlanSummaryTests(unittest.TestCase):
    def test_missing_or_empty_plan_is_none(self) -> None:
        self.assertIsNone(route_plan_summary(None))
        self.assertIsNone(route_plan_summary({}))
        self.assertIsNone(route_plan_summary({"routePlan": []}))
        self.assertIsNone(route_plan_summary({"routePlan": "nope"}))

    def test_extracts_venue_and_per_hop_amounts(self) -> None:
        payload = {
            "routePlan": [
                {
                    "swapInfo": {
                        "label": "Pump.fun",
                        "ammKey": "AMM123",
                        "inAmount": "100000000",
                        "outAmount": "305686654888",
                    },
                    "bps": 10000,
                }
            ]
        }
        hops = route_plan_summary(payload)
        self.assertEqual(len(hops), 1)
        self.assertEqual(hops[0]["label"], "Pump.fun")
        self.assertEqual(hops[0]["amm"], "AMM123")
        self.assertEqual(hops[0]["in_amount"], "100000000")
        self.assertEqual(hops[0]["out_amount"], "305686654888")
        self.assertEqual(hops[0]["bps"], 10000)

    def test_handles_multiple_hops_and_bad_entries(self) -> None:
        payload = {
            "routePlan": [
                {"swapInfo": {"label": "A", "ammKey": "x"}, "bps": 5000},
                "not-a-dict",
                {"swapInfo": {"label": "B", "ammKey": "y"}, "bps": 5000},
            ]
        }
        hops = route_plan_summary(payload)
        self.assertEqual([h["label"] for h in hops], ["A", "B"])

    def test_missing_swap_info_does_not_crash(self) -> None:
        hops = route_plan_summary({"routePlan": [{"bps": 10000}]})
        self.assertEqual(len(hops), 1)
        self.assertIsNone(hops[0]["label"])
        self.assertIsNone(hops[0]["amm"])


if __name__ == "__main__":
    unittest.main()