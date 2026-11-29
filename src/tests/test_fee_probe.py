"""Tests for the one-shot round-trip fee probe.

The probe spends real SOL when ``--execute`` is passed, so the guards that stop
it from spending the wrong amount, on the wrong token, without the second opt-in
are pinned here rather than trusted to review.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from fee_probe import (  # noqa: E402
    DEFAULT_NOTIONAL_SOL,
    DEPLOYED_OVERLAY_ROUND_TRIP_BPS,
    HARD_MAX_NOTIONAL_SOL,
    deviation_bps,
    executed_amounts,
    main,
    render,
    round_trip_bps,
    validate,
    write_record,
)

MINT = "So11111111111111111111111111111111111111112"
TOKEN = "7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU"


def _fill(quoted_out: int, executed_out: int, quoted_in: int, executed_in: int):
    quote = SimpleNamespace(
        raw={
            "order": {"outAmount": str(quoted_out), "inAmount": str(quoted_in)},
            "execute": {
                "outputAmountResult": str(executed_out),
                "inputAmountResult": str(executed_in),
            },
        }
    )
    return SimpleNamespace(quote=quote)


class DeviationTests(unittest.TestCase):
    def test_a_fill_worse_than_quote_is_negative(self) -> None:
        self.assertAlmostEqual(deviation_bps(99, 100), -100.0, places=6)

    def test_a_fill_better_than_quote_is_positive(self) -> None:
        self.assertAlmostEqual(deviation_bps(101, 100), 100.0, places=6)

    def test_a_missing_reference_is_not_a_perfect_fill(self) -> None:
        # Returning 0 here would silently report "no slippage" for a leg that
        # was never quoted, which is the failure mode that flatters a probe.
        self.assertIsNone(deviation_bps(100, 0))
        self.assertIsNone(deviation_bps(100, None))

    def test_round_trip_is_measured_against_sol_in(self) -> None:
        # 0.1 SOL in, 0.0975 SOL out: 250 bps of round-trip cost.
        self.assertAlmostEqual(
            round_trip_bps(100_000_000, 97_500_000), -250.0, places=6
        )


class ExecutedAmountTests(unittest.TestCase):
    def test_executed_amounts_come_from_the_execute_response(self) -> None:
        fill = _fill(
            quoted_out=1_000, executed_out=980, quoted_in=500, executed_in=500
        )
        self.assertEqual(executed_amounts(fill), (1_000, 980, 500, 500))

    def test_missing_execute_amounts_fall_back_to_the_quote(self) -> None:
        quote = SimpleNamespace(
            raw={"order": {"outAmount": "1000", "inAmount": "500"}}
        )
        self.assertEqual(
            executed_amounts(SimpleNamespace(quote=quote)), (1000, 1000, 500, 500)
        )

    def test_a_fill_with_no_raw_payload_is_safe(self) -> None:
        self.assertEqual(
            executed_amounts(SimpleNamespace(quote=SimpleNamespace(raw=None))),
            (0, 0, 0, 0),
        )


class GuardTests(unittest.TestCase):
    def test_default_notional_matches_the_lane(self) -> None:
        # Probing at a different size changes the priority-fee share and would
        # measure an artefact rather than the lane's cost.
        self.assertEqual(DEFAULT_NOTIONAL_SOL, 0.1)

    def test_execute_without_accepting_the_loss_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            validate(
                mint=TOKEN,
                notional_sol=0.1,
                execute=True,
                accepted=False,
            )

    def test_notional_above_the_probe_cap_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            validate(
                mint=TOKEN,
                notional_sol=HARD_MAX_NOTIONAL_SOL + 0.01,
                execute=False,
                accepted=True,
            )

    def test_zero_and_negative_notional_are_refused(self) -> None:
        for value in (0.0, -0.1):
            with self.assertRaises(ValueError):
                validate(
                    mint=TOKEN, notional_sol=value, execute=False, accepted=True
                )

    def test_wrapped_sol_is_refused_as_a_target(self) -> None:
        with self.assertRaises(ValueError):
            validate(
                mint=MINT, notional_sol=0.1, execute=False, accepted=True
            )

    def test_empty_mint_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            validate(mint="  ", notional_sol=0.1, execute=False, accepted=True)

    def test_valid_quote_only_invocation_passes(self) -> None:
        validate(mint=TOKEN, notional_sol=0.1, execute=False, accepted=False)

    def test_main_exits_2_on_a_refused_invocation(self) -> None:
        self.assertEqual(
            main(["--mint", TOKEN, "--notional-sol", "5", "--execute"]), 2
        )


class RenderTests(unittest.TestCase):
    def _record(self, **overrides):
        record = {
            "mode": "execute",
            "mint": TOKEN,
            "notional_sol": 0.1,
            "slippage_bps": 50,
            "entry": {
                "in_amount": 100_000_000,
                "out_amount": 1_000_000_000,
                "price_impact_pct": -1.5,
                "router": "jupiter",
                "slippage_bps": 50,
                "latency_ms": 120,
                "quoted_out": 1_000_000_000,
                "executed_out": 998_000_000,
                "quoted_in": 100_000_000,
                "executed_in": 100_000_000,
                "fill_vs_quote_bps": -20.0,
            },
            "exit": {
                "in_amount": 1_000_000_000,
                "out_amount": 99_000_000,
                "price_impact_pct": -1.2,
                "router": "jupiter",
                "slippage_bps": 50,
                "latency_ms": 140,
                "quoted_out": 99_500_000,
                "executed_out": 99_000_000,
                "quoted_in": 1_000_000_000,
                "executed_in": 1_000_000_000,
                "fill_vs_quote_bps": -50.3,
            },
            "quote_implied_round_trip_bps": -1_000.0,
            "unmodeled_round_trip_bps": -70.3,
            "open_position": None,
        }
        record.update(overrides)
        return record

    def test_overlay_larger_than_the_measured_cost_is_called_conservative(
        self,
    ) -> None:
        text = render(self._record())
        self.assertIn("overlay is conservative", text)
        self.assertIn(f"{DEPLOYED_OVERLAY_ROUND_TRIP_BPS:+.0f} bps", text)

    def test_an_overlay_smaller_than_the_measured_cost_is_called_too_small(
        self,
    ) -> None:
        text = render(self._record(unmodeled_round_trip_bps=-400.0))
        self.assertIn("overlay is too small", text)

    def test_quote_only_says_the_executed_term_is_missing(self) -> None:
        record = self._record(
            mode="quote_only",
            entry=None,
            exit=None,
            unmodeled_round_trip_bps=None,
        )
        self.assertIn("not measured", render(record))

    def test_an_open_position_is_shouted_about(self) -> None:
        record = self._record(
            open_position={
                "mint": TOKEN,
                "tokens": 1234.5,
                "entry_signature": "sig",
                "error": "live_execute_timeout: boom",
            }
        )
        text = render(record)
        self.assertIn("POSITION LEFT OPEN", text)
        self.assertIn("1234.5", text)
        self.assertIn("Sell this amount", text)


class RecordTests(unittest.TestCase):
    def test_record_round_trips_through_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = write_record({"mint": TOKEN, "n": 1}, Path(tmp))
            self.assertTrue(path.exists())
            self.assertEqual(json.loads(path.read_text())["mint"], TOKEN)


if __name__ == "__main__":
    unittest.main()
