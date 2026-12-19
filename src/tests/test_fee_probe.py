"""Tests for the one-shot round-trip fee probe.

The probe spends real SOL when ``--execute`` is passed, so the guards that stop
it from spending the wrong amount, on the wrong token, without the second opt-in
are pinned here rather than trusted to review.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import fee_probe  # noqa: E402
from fee_probe import (  # noqa: E402
    DEFAULT_NOTIONAL_SOL,
    DEPLOYED_OVERLAY_ROUND_TRIP_BPS,
    HARD_MAX_NOTIONAL_SOL,
    _filled_leg,
    deviation_bps,
    executed_amounts,
    fee_fields,
    main,
    probe_environment,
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
            "prepared": {
                "outAmount": str(quoted_out),
                "inAmount": str(quoted_in),
            },
            "execute": {
                "totalOutputAmount": str(executed_out),
                "totalInputAmount": str(executed_in),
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
        self.assertIsNone(deviation_bps(None, 100))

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

    def test_route_result_amounts_are_not_used_as_wallet_amounts(self) -> None:
        quote = SimpleNamespace(
            raw={
                "prepared": {"outAmount": "1000", "inAmount": "500"},
                "execute": {
                    "outputAmountResult": "990",
                    "totalOutputAmount": "980",
                    "inputAmountResult": "499",
                    "totalInputAmount": "500",
                },
            }
        )
        self.assertEqual(executed_amounts(SimpleNamespace(quote=quote)), (1000, 980, 500, 500))

    def test_missing_execute_amounts_do_not_fall_back_to_the_quote(self) -> None:
        quote = SimpleNamespace(
            raw={
                "prepared": {"outAmount": "1000", "inAmount": "500"},
                "execute": {},
            }
        )
        self.assertEqual(
            executed_amounts(SimpleNamespace(quote=quote)),
            (1000, None, 500, None),
        )

    def test_a_fill_with_no_raw_payload_is_safe(self) -> None:
        self.assertEqual(
            executed_amounts(SimpleNamespace(quote=SimpleNamespace(raw=None))),
            (0, None, 0, None),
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


class FeeFieldTests(unittest.TestCase):
    """A gasless quote is not a cost measurement, so it has to be detectable."""

    def test_a_self_paid_quote_is_not_gasless(self) -> None:
        payload = SimpleNamespace(
            raw={
                "feeBps": 10,
                "platformFee": {"feeBps": 10},
                "taker": "TAKER",
                "signatureFeePayer": "TAKER",
                "router": "metis",
            }
        )
        fields = fee_fields(payload)
        self.assertFalse(fields["gasless"])
        self.assertEqual(fields["fee_bps"], 10)
        self.assertEqual(fields["platform_fee_bps"], 10)

    def test_a_sponsored_quote_is_gasless(self) -> None:
        payload = SimpleNamespace(
            raw={
                "taker": "TAKER",
                "signatureFeePayer": "gasTzr94Pmp4Gf8vknQnqxeYxdgwFjbgdJa4msYRpnB",
                "router": "metis",
            }
        )
        self.assertTrue(fee_fields(payload)["gasless"])

    def test_a_quote_without_a_taker_is_not_gasless(self) -> None:
        # The paper lane quotes with no taker; that is absence, not sponsorship.
        payload = SimpleNamespace(raw={"feeBps": 10, "signatureFeePayer": None})
        self.assertFalse(fee_fields(payload)["gasless"])

    def test_live_fills_read_the_prepared_order(self) -> None:
        # LiveSolanaExecutor stores the /order body under raw['prepared'].
        payload = SimpleNamespace(
            raw={
                "prepared": {
                    "feeBps": 10,
                    "taker": "T",
                    "signatureFeePayer": "MM",
                },
                "execute": {},
            }
        )
        fields = fee_fields(payload)
        self.assertTrue(fields["gasless"])
        self.assertEqual(fields["fee_bps"], 10)

    def test_legacy_fixture_still_reads_raw_order(self) -> None:
        payload = SimpleNamespace(
            raw={
                "order": {
                    "feeBps": 10,
                    "taker": "T",
                    "signatureFeePayer": "MM",
                },
                "execute": {},
            }
        )
        fields = fee_fields(payload)
        self.assertTrue(fields["gasless"])
        self.assertEqual(fields["fee_bps"], 10)

    def test_filled_leg_marks_partial_execute_amounts_missing(self) -> None:
        fill = SimpleNamespace(
            quote=SimpleNamespace(
                in_amount=500,
                out_amount=1000,
                price_sol=0.01,
                price_impact_pct=-1.0,
                router="metis",
                request_id="r1",
                slippage_bps=50,
                latency_ms=10,
                quoted_at_ms=1,
                raw={
                    "prepared": {"outAmount": "1000", "inAmount": "500"},
                    "execute": {"totalOutputAmount": "990"},
                },
            ),
            signature="sig",
            size=10.0,
            value_sol=0.1,
        )
        leg = _filled_leg(fill)
        self.assertTrue(leg["executed_amounts_missing"])
        self.assertIsNone(leg["executed_in"])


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

    def test_missing_execute_amounts_are_reported_not_hidden(self) -> None:
        record = self._record(unmodeled_round_trip_bps=None)
        record["entry"].update(
            {
                "executed_out": None,
                "executed_in": None,
                "executed_amounts_missing": True,
                "fill_vs_quote_bps": None,
            }
        )
        text = render(record)
        entry_text = text.split("## exit")[0]
        self.assertIn("executed amounts missing", entry_text)
        self.assertNotIn("fill vs quote: **", entry_text)
        self.assertIn("executed-vs-quote term is not measured", text)

    def test_a_gasless_leg_is_not_compared_to_the_overlay(self) -> None:
        record = self._record(unmodeled_round_trip_bps=-10.0)
        record["entry"]["gasless"] = True
        text = render(record)
        self.assertIn("Not a valid cost measurement", text)
        self.assertIn("not comparable to the overlay", text)
        self.assertNotIn("overlay is conservative", text)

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


class EnvironmentTests(unittest.TestCase):
    """``.env`` supplies the key, but never the switch that arms the probe."""

    def test_real_environment_wins_over_the_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text("SOLANA_RPC_URL=from-file\n", encoding="utf-8")
            os.environ["SOLANA_RPC_URL"] = "from-shell"
            try:
                env = probe_environment(path)
            finally:
                del os.environ["SOLANA_RPC_URL"]
            self.assertEqual(env["SOLANA_RPC_URL"], "from-shell")

    def test_the_live_switch_is_never_inherited_from_the_file(self) -> None:
        # A lane that left LIVE_TRADING_ENABLED=1 in .env must not arm the probe.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text(
                "LIVE_TRADING_ENABLED=1\nSOLANA_PRIVATE_KEY=abc\n",
                encoding="utf-8",
            )
            env = probe_environment(path)
            self.assertNotIn("LIVE_TRADING_ENABLED", env)
            self.assertEqual(env["SOLANA_PRIVATE_KEY"], "abc")

    def test_a_missing_file_is_not_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = probe_environment(Path(tmp) / "absent")
            self.assertIsInstance(env, dict)


class FilledLegTests(unittest.TestCase):
    def test_a_filled_leg_reports_the_gap_it_closed_at(self) -> None:
        fill = SimpleNamespace(
            quote=SimpleNamespace(
                in_amount=500,
                out_amount=1000,
                price_sol=0.01,
                price_impact_pct=-1.0,
                router="metis",
                request_id="r1",
                slippage_bps=50,
                latency_ms=10,
                quoted_at_ms=1,
                raw={
                    "prepared": {"outAmount": "1000", "inAmount": "500"},
                    "execute": {
                        "totalOutputAmount": "990",
                        "totalInputAmount": "500",
                    },
                },
            ),
            signature="sig",
            size=10.0,
            value_sol=0.1,
        )
        leg = _filled_leg(fill)
        self.assertAlmostEqual(leg["fill_vs_quote_bps"], -100.0, places=6)
        self.assertEqual(leg["executed_out"], 990)
        self.assertEqual(leg["signature"], "sig")


class ExecuteGuardTests(unittest.IsolatedAsyncioTestCase):
    """The signing path must refuse before it can build an order.

    ``probe_environment`` is patched so these tests never read the real ``.env``
    and can therefore never reach a broadcast.
    """

    async def test_execute_refuses_without_the_second_opt_in(self) -> None:
        with mock.patch.object(fee_probe, "probe_environment", return_value={}):
            with self.assertRaises(RuntimeError):
                await fee_probe.execute(TOKEN, 0.1, 50)

    async def test_execute_refuses_with_the_flag_but_no_key(self) -> None:
        env = {"LIVE_TRADING_ENABLED": "1"}
        with mock.patch.object(
            fee_probe, "probe_environment", return_value=env
        ):
            with self.assertRaises(ValueError):
                await fee_probe.execute(TOKEN, 0.1, 50)


class RecordTests(unittest.TestCase):
    def test_record_round_trips_through_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = write_record({"mint": TOKEN, "n": 1}, Path(tmp))
            self.assertTrue(path.exists())
            self.assertEqual(json.loads(path.read_text())["mint"], TOKEN)


if __name__ == "__main__":
    unittest.main()
