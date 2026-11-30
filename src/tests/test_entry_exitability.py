"""Tests for the pre-registered entry-time exitability gate.

Covers ``src/paper_bot/entry_exitability.py`` (pure decision logic) and the
engine wiring that turns it into a paper-lane entry rejection.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from paper_bot.broker import BrokerConfig, PaperBroker  # noqa: E402
from paper_bot.engine import EngineConfig, PaperEngine  # noqa: E402
from paper_bot.entry_exitability import (  # noqa: E402
    STATUS_PASS,
    STATUS_REJECT_DUST,
    STATUS_REJECT_NO_ROUTE,
    STATUS_REJECT_QUOTE_UNAVAILABLE,
    STATUS_REJECT_STALE,
    STATUS_REJECT_INVALID,
    classify_entry_exitability,
)
from paper_bot.history import MarketHistory  # noqa: E402
from paper_bot.models import FillQuote, Signal, TradeEvent  # noqa: E402
from paper_bot.signals import SCANNER_ENTRY_EXITABILITY_V1_RULE, GateConfig  # noqa: E402
from paper_bot.wallet import PaperWallet, WalletConfig  # noqa: E402

MINT = "So11111111111111111111111111111111111111112"
SIGNAL_TS = 1_800_000_000_000
NOW_MS = SIGNAL_TS


def _verdict(**overrides) -> object:
    defaults = dict(
        ratio=0.5,
        dust_ratio_max=0.01,
        entry_cost_sol=0.10125,
        size_tokens=5.0,
        exit_price_sol=0.02,
        fee=0.0125,
        slippage=0.0,
        pair_elapsed_ms=0,
        max_pair_elapsed_ms=3_000,
    )
    defaults.update(overrides)
    return classify_entry_exitability(**defaults)


class ClassifyTests(unittest.TestCase):
    def test_ratio_above_dust_passes(self) -> None:
        v = _verdict(ratio=0.9756, entry_cost_sol=0.10125, size_tokens=5.0, exit_price_sol=0.02, fee=0.0125, slippage=0.0)
        self.assertEqual(v.status, STATUS_PASS)
        self.assertFalse(v.rejected)

    def test_ratio_at_or_below_dust_is_rejected(self) -> None:
        self.assertEqual(_verdict(ratio=0.01).status, STATUS_REJECT_DUST)
        self.assertEqual(_verdict(ratio=0.0099).status, STATUS_REJECT_DUST)

    def test_no_route_beats_the_dust_check(self) -> None:
        v = _verdict(ratio=None, quote_failed_reason="quote_no_route")
        self.assertEqual(v.status, STATUS_REJECT_NO_ROUTE)
        self.assertTrue(v.rejected)

    def test_transient_quote_failure_is_unavailable_not_dust(self) -> None:
        self.assertEqual(
            _verdict(ratio=None, quote_failed_reason="quote_timeout").status,
            STATUS_REJECT_QUOTE_UNAVAILABLE,
        )
        self.assertEqual(
            _verdict(ratio=None, quote_failed_reason="quote_rate_limited").status,
            STATUS_REJECT_QUOTE_UNAVAILABLE,
        )

    def test_bad_request_is_invalid(self) -> None:
        self.assertEqual(
            _verdict(ratio=None, quote_failed_reason="quote_bad_request").status,
            STATUS_REJECT_INVALID,
        )

    def test_stale_pair_is_rejected(self) -> None:
        self.assertEqual(_verdict(ratio=0.5, pair_elapsed_ms=3_001).status, STATUS_REJECT_STALE)
        self.assertEqual(_verdict(ratio=0.5, pair_elapsed_ms=3_000).status, STATUS_PASS)

    def test_unevaluable_ratio_fails_closed(self) -> None:
        self.assertEqual(_verdict(ratio=None).status, STATUS_REJECT_INVALID)

    def test_skip_reason_is_kebab_or_snake_free(self) -> None:
        from paper_bot.entry_exitability import entry_exitability_skip_reason

        self.assertEqual(entry_exitability_skip_reason(_verdict(ratio=0.5)), "entry_exitability_pass")
        self.assertEqual(entry_exitability_skip_reason(_verdict(ratio=0.001)), "entry_exitability_reject_dust")


class EngineGateTests(unittest.IsolatedAsyncioTestCase):
    NOW_MS = SIGNAL_TS

    class FakeQuotes:
        def __init__(self, *, entry_price: float, exit_price: float) -> None:
            self.entry_price = entry_price
            self.exit_price = exit_price
            self.actions: list[str] = []
            self.exit_calls = 0

        async def entry_quote(
            self,
            mint: str,
            notional_sol: float,
            reference_price_sol: float | None,
            *,
            decimals: int | None = None,
        ) -> FillQuote:
            size = notional_sol / self.entry_price
            return FillQuote(
                price_sol=self.entry_price,
                source="test",
                in_amount=int(notional_sol * 1_000_000_000),
                out_amount=int(size),
                quoted_at_ms=1_800_000_000_000,
            )

        async def exit_quote(
            self,
            mint: str,
            size_tokens: float,
            reference_price_sol: float | None,
            *,
            decimals: int | None = None,
            action: str = "exit",
        ) -> FillQuote:
            self.exit_calls += 1
            self.actions.append(action)
            return FillQuote(
                price_sol=self.exit_price,
                source="test",
                in_amount=int(size_tokens),
                out_amount=int(size_tokens * self.exit_price * 1_000_000_000),
                quoted_at_ms=1_800_000_000_001,
            )

    def make_engine(
        self,
        quotes: "EngineGateTests.FakeQuotes",
        *,
        rule: str = SCANNER_ENTRY_EXITABILITY_V1_RULE,
        gate_enabled: bool = True,
        dust_ratio_max: float = 0.01,
    ) -> PaperEngine:
        wallet = PaperWallet(WalletConfig(starting_sol=10.0))
        broker = PaperBroker(
            BrokerConfig(notional_sol=0.1, fee=0.0125, slippage=0.0),
            wallet=wallet,
        )
        return PaperEngine(
            config=EngineConfig(
                entry_delay_ms=5_000,
                max_entry_delay_ms=60_000,
                live=True,
                preflight_exit_route=True,
                horizon_ms=300_000,
                entry_exitability_gate=gate_enabled,
                entry_exitability_dust_ratio_max=dust_ratio_max,
                entry_exitability_max_pair_elapsed_ms=3_000,
            ),
            broker=broker,
            quotes=quotes,
            history=MarketHistory(),
            gate=GateConfig(rule=rule),
            store=None,
            clock=lambda: self.NOW_MS,
        )

    def signal(self, features: dict[str, float | None] | None = None) -> Signal:
        return Signal(
            token_address=MINT,
            signal_ts_ms=self.NOW_MS - 10_000,
            received_ts_ms=self.NOW_MS,
            channel="@test",
            message_id=1,
            network="solana",
            address_status="confirmed",
            address_type="mint",
            message_type="buy",
            is_buy_signal=True,
            is_confirmed_buy_signal=True,
            features=dict(features or {}),
        )

    async def enter(self, engine: PaperEngine) -> None:
        await engine.on_signal(self.signal({"dex": "Pumpfunamm", "liquidity_usd": 50_000.0}))
        await engine.on_trade(
            TradeEvent(
                mint=MINT,
                timestamp_ms=self.NOW_MS,
                event_index=0,
                action="buy",
                price_sol=0.02,
                token_amount=100.0,
                quote_amount=2.0,
                quote_mint=MINT,
            ),
            await_actions=True,
        )

    async def test_gate_passes_when_round_trip_is_healthy(self) -> None:
        quotes = self.FakeQuotes(entry_price=0.02, exit_price=0.02)
        engine = self.make_engine(quotes)
        await self.enter(engine)
        self.assertIn(MINT, engine.positions)
        self.assertNotIn(MINT, engine.pending)
        self.assertEqual(quotes.actions, ["preflight"])

    async def test_gate_rejects_dust_before_reserving(self) -> None:
        # net proceeds = size * price * (1-fee) = 5 * 0.0002 * 0.9875 ≈ 0.00099
        # vs entry cost 0.10125 -> ratio ≈ 0.0098 <= 0.01 -> REJECT_DUST.
        quotes = self.FakeQuotes(entry_price=0.02, exit_price=0.0002)
        engine = self.make_engine(quotes)
        before = engine.broker.wallet.sol_balance
        await self.enter(engine)
        self.assertNotIn(MINT, engine.positions)
        self.assertNotIn(MINT, engine.pending)
        self.assertEqual(engine.broker.wallet.sol_balance, before)
        self.assertEqual(engine.skips[-1].reason, "entry_exitability_reject_dust")
        self.assertIn("dust", engine.skips[-1].detail or "")
        # No exit quote path was used for a reserve: the gate rejected.
        self.assertEqual(quotes.actions, ["preflight"])

    async def test_gate_fails_closed_on_no_route(self) -> None:
        class NoRouteQuotes(self.FakeQuotes):
            async def exit_quote(
                self,
                mint: str,
                size_tokens: float,
                reference_price_sol: float | None,
                *,
                decimals: int | None = None,
                action: str = "exit",
            ) -> FillQuote:
                self.exit_calls += 1
                self.actions.append(action)
                from paper_bot.quotes import QuoteError

                raise QuoteError("quote_no_route", "no route for exact amount")

        quotes = NoRouteQuotes(entry_price=0.02, exit_price=0.02)
        engine = self.make_engine(quotes)
        before = engine.broker.wallet.sol_balance
        await self.enter(engine)
        self.assertNotIn(MINT, engine.positions)
        self.assertEqual(engine.broker.wallet.sol_balance, before)
        self.assertEqual(engine.skips[-1].reason, "entry_exitability_reject_no_route")

    async def test_frozen_lane_is_unaffected_by_the_experiment_flag(self) -> None:
        # The experiment flag alone must not touch a frozen lane: the gate only
        # applies when the *running rule* is the pre-registered experiment lane.
        quotes = self.FakeQuotes(entry_price=0.02, exit_price=0.02)
        engine = self.make_engine(
            quotes, rule="scanner_pumpfun_amm", gate_enabled=True
        )
        await self.enter(engine)
        self.assertIn(MINT, engine.positions)
        self.assertEqual(quotes.actions, ["preflight"])

    def test_engine_config_validates_the_dust_floor(self) -> None:
        with self.assertRaises(ValueError):
            EngineConfig(live=True, entry_exitability_gate=True, entry_exitability_dust_ratio_max=0.0)


if __name__ == "__main__":
    unittest.main()
