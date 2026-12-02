"""Tests for the paper stream migrate lane.

These pin the contract, not a result: the entry waits for a BUY print, the
liquidity gate rejects thin migrations, the exit is a 60 s mark with a -100 %
write-off when stale, and the PnL uses the same formula as the exit study.
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from stream_migrate_lane import (  # noqa: E402
    WSOL_MINT,
    FilterRecorder,
    LaneConfig,
    PendingEntry,
    StreamMigrateLane,
    canonical_notional_sol,
    format_close_message,
    format_open_message,
    is_liquidity_candidate,
    pick_exit_price,
    trade_return,
)
from paper_bot.models import FillQuote  # noqa: E402
from paper_bot.quotes import QuoteError  # noqa: E402


def migrate(**overrides):
    event = {
        "action": "migrate",
        "mint": "MINT",
        "timestamp": 1_000_000,
        "quoteInPool": 40.0,
        "quoteMint": WSOL_MINT,
        "pool": "pump-amm",
        "priceSol": 1e-6,
        "marketCapSol": 200.0,
    }
    event.update(overrides)
    return event


def buy(ts, px, *, notional=0.05, mint="MINT"):
    return {
        "action": "buy",
        "mint": mint,
        "timestamp": ts,
        "priceSol": px,
        "quoteAmount": notional,
        "quoteMint": WSOL_MINT,
    }


class PrimitiveTests(unittest.TestCase):
    def test_trade_return_matches_the_study_formula(self) -> None:
        ret, pnl = trade_return(1.0, 1.5, fee=0.0125, notional_sol=0.1)
        self.assertAlmostEqual(ret, 0.5)
        self.assertAlmostEqual(pnl, 0.1 * (1.5 * 0.9875 / 1.0125 - 1.0))

    def test_write_off_loses_the_whole_notional(self) -> None:
        ret, pnl = trade_return(1.0, None, fee=0.0125, notional_sol=0.1)
        self.assertEqual(ret, -1.0)
        self.assertAlmostEqual(pnl, -0.1)

    def test_return_is_capped_at_999_pct(self) -> None:
        ret, _ = trade_return(1.0, 1_000_000.0, fee=0.0, notional_sol=0.1)
        self.assertAlmostEqual(ret, 9.99)

    def test_canonical_notional_handles_sol_usdc_and_fallback(self) -> None:
        self.assertAlmostEqual(
            canonical_notional_sol(
                {"quoteAmount": 0.5, "quoteMint": WSOL_MINT}
            ),
            0.5,
        )
        self.assertAlmostEqual(
            canonical_notional_sol(
                {
                    "quoteAmount": 100.0,
                    "quoteMint": "USDC",
                    "quotePriceSol": 0.01,
                }
            ),
            1.0,
        )
        self.assertAlmostEqual(
            canonical_notional_sol(
                {"tokenAmount": 1_000.0, "priceSol": 0.001}
            ),
            1.0,
        )

    def test_liquidity_gate_requires_threshold_and_pool(self) -> None:
        self.assertTrue(
            is_liquidity_candidate(40.0, "pump-amm", min_liquidity_sol=30.0)
        )
        self.assertFalse(
            is_liquidity_candidate(20.0, "pump-amm", min_liquidity_sol=30.0)
        )
        self.assertFalse(
            is_liquidity_candidate(40.0, "raydium", min_liquidity_sol=30.0)
        )
        self.assertFalse(
            is_liquidity_candidate(None, "pump-amm", min_liquidity_sol=30.0)
        )
        self.assertFalse(
            is_liquidity_candidate(
                40.0,
                "pump-amm",
                min_liquidity_sol=30.0,
                quote_mint="USDC",
            )
        )
        self.assertTrue(
            is_liquidity_candidate(
                40.0,
                "pump-amm",
                min_liquidity_sol=30.0,
                quote_mint=WSOL_MINT,
            )
        )

    def test_pick_exit_price_honours_freshness(self) -> None:
        prints = [(0, 1.0), (5_000, 2.0)]
        self.assertEqual(
            pick_exit_price(prints, 10_000, freshness_ms=6_000), 2.0
        )
        self.assertIsNone(
            pick_exit_price(prints, 10_000, freshness_ms=4_000)
        )


class LaneTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.config = LaneConfig(
            run_dir=Path(self.tmp.name),
            record_filters=False,
            min_liquidity_sol=30.0,
            horizon_ms=60_000,
            freshness_ms=60_000,
        )
        self.lane = StreamMigrateLane(self.config, {})

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def feed(self, event) -> None:
        self.lane.handle_raw(json.dumps(event))

    def test_migrate_then_buy_opens_and_60s_mark_closes(self) -> None:
        self.feed(migrate())
        self.assertIn("MINT", self.lane.pending)
        self.feed(buy(1_000_100, 1e-6))
        self.assertIn("MINT", self.lane.positions)

        # Price doubles before the deadline.
        self.feed(buy(1_030_000, 2e-6))
        self.lane.close_due(1_060_100)

        self.assertEqual(len(self.lane.trades), 1)
        trade = self.lane.trades[0]
        self.assertEqual(trade["exit_px"], 2e-6)
        self.assertAlmostEqual(trade["return_pct"], 1.0)
        self.assertAlmostEqual(
            trade["pnl_sol"], 0.1 * (2.0 * 0.9875 / 1.0125 - 1.0)
        )

    def test_thin_migration_is_rejected(self) -> None:
        self.feed(migrate(quoteInPool=20.0))
        self.assertNotIn("MINT", self.lane.pending)
        self.assertEqual(self.lane.skips["liquidity_or_pool"], 1)

    def test_non_wsol_quote_is_rejected(self) -> None:
        # A huge quoteInPool in a non-SOL quote is not 439k SOL of liquidity.
        self.feed(migrate(quoteMint="USDC", quoteInPool=439_155.0))
        self.assertNotIn("MINT", self.lane.pending)
        self.assertEqual(self.lane.skips["non_wsol_quote"], 1)

    def test_no_buy_in_window_expires(self) -> None:
        self.feed(migrate())
        self.lane.expire_pending(1_005_001)
        self.assertNotIn("MINT", self.lane.pending)
        self.assertEqual(self.lane.skips["entry_window_expired"], 1)

    def test_small_buy_does_not_enter(self) -> None:
        self.feed(migrate())
        self.feed(buy(1_000_100, 1e-6, notional=0.001))
        self.assertNotIn("MINT", self.lane.positions)

    def test_stale_mark_writes_off(self) -> None:
        config = LaneConfig(
            run_dir=Path(self.tmp.name),
            record_filters=False,
            min_liquidity_sol=30.0,
            horizon_ms=10_000,
            freshness_ms=1_000,
        )
        lane = StreamMigrateLane(config, {})
        lane.handle_raw(json.dumps(migrate()))
        lane.handle_raw(json.dumps(buy(1_000_100, 1e-6)))
        lane.close_due(1_010_100)
        self.assertEqual(len(lane.trades), 1)
        self.assertEqual(lane.trades[0]["return_pct"], -1.0)
        self.assertAlmostEqual(lane.trades[0]["pnl_sol"], -0.1)
        self.assertEqual(lane.trades[0]["exit_reason"], "write_off")

    def test_state_round_trips_open_positions(self) -> None:
        self.feed(migrate())
        self.feed(buy(1_000_100, 1e-6))
        self.lane.persist_state()

        restored = StreamMigrateLane(self.config, {})
        restored.load_state(now_ms=1_000_200)
        self.assertIn("MINT", restored.positions)
        self.assertEqual(restored.positions["MINT"].entry_ts, 1_000_100)

    def test_quote_counters_restore_from_the_audit_file(self) -> None:
        rows = [
            {"kind": "entry", "ok": True},
            {"kind": "exit", "ok": False},
            {"kind": "entry", "ok": True},
        ]
        (Path(self.tmp.name) / "quotes.jsonl").write_text(
            "\n".join(json.dumps(row) for row in rows) + "\n",
            encoding="utf-8",
        )
        restored = StreamMigrateLane(self.config, {})
        restored.load_state(now_ms=1_000_200)
        self.assertEqual(restored.quote_ok["entry"], 2)
        self.assertEqual(restored.quote_errors["exit"], 1)

    def test_shutdown_does_not_force_close(self) -> None:
        self.feed(migrate())
        self.feed(buy(1_000_100, 1e-6))

        asyncio.run(self.lane.shutdown())

        self.assertEqual(self.lane.trades, [])
        restored = StreamMigrateLane(self.config, {})
        restored.load_state(now_ms=1_000_200)
        self.assertIn("MINT", restored.positions)


class QuoteGateTests(unittest.TestCase):
    """The lane must exercise the same Jupiter endpoints live trading uses."""

    def _lane(self, tmp: str, *, quotes) -> StreamMigrateLane:
        config = LaneConfig(
            run_dir=Path(tmp),
            record_filters=False,
            quote_checks=True,
            entry_quote_required=True,
            quote_timeout_s=0.2,
        )
        lane = StreamMigrateLane(config, {})
        lane.quotes = quotes  # type: ignore[assignment]
        return lane

    def test_entry_is_skipped_when_the_buy_route_is_missing(self) -> None:
        class NoRoute:
            async def entry_quote(self, *args, **kwargs):
                raise QuoteError("quote_no_route", "not indexed")

            async def exit_quote(self, *args, **kwargs):
                raise QuoteError("quote_no_route", "not indexed")

        async def scenario(tmp: str) -> None:
            lane = self._lane(tmp, quotes=NoRoute())
            lane.handle_raw(json.dumps(migrate()))
            lane.handle_raw(json.dumps(buy(1_000_100, 1e-6)))
            await asyncio.sleep(0.05)
            self.assertEqual(lane.positions, {})
            self.assertEqual(lane.skips["entry_quote_unavailable"], 1)

        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(scenario(tmp))
            rows = [
                json.loads(line)
                for line in (Path(tmp) / "quotes.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
            ]
            self.assertEqual(rows[0]["kind"], "entry")
            self.assertFalse(rows[0]["ok"])
            self.assertIn("quote_no_route", rows[0]["error"])

    def test_entry_opens_at_the_print_after_the_quote_succeeds(self) -> None:
        quoted: list[float] = []

        class Routed:
            async def entry_quote(self, mint, notional_sol, reference_price_sol, **kwargs):
                quoted.append(notional_sol)
                return FillQuote(
                    price_sol=1e-6,
                    source="jupiter",
                    in_amount=100_000_000,
                    out_amount=100_000_000_000,
                )

            async def exit_quote(self, *args, **kwargs):
                return FillQuote(
                    price_sol=1e-6,
                    source="jupiter",
                    in_amount=1,
                    out_amount=1,
                )

            async def sell_quote_raw(self, mint, amount_raw, **kwargs):
                return FillQuote(
                    price_sol=1e-6,
                    source="jupiter",
                    in_amount=amount_raw,
                    out_amount=100_000_000,
                )

        async def scenario(tmp: str) -> None:
            lane = self._lane(tmp, quotes=Routed())
            lane.handle_raw(json.dumps(migrate()))
            # The feed print is far larger than the order the lane places.
            lane.handle_raw(json.dumps(buy(1_000_100, 1.2e-6, notional=2_823.0)))
            await asyncio.sleep(0.05)
            self.assertIn("MINT", lane.positions)
            self.assertEqual(lane.positions["MINT"].entry_ts, 1_000_100)
            self.assertAlmostEqual(lane.positions["MINT"].entry_px, 1.2e-6)
            self.assertAlmostEqual(quoted[0], lane.config.notional_sol)

            lane.handle_raw(json.dumps(buy(1_030_000, 2.4e-6)))
            lane.close_due(1_060_100)
            await asyncio.sleep(0.05)
            self.assertEqual(len(lane.trades), 1)
            self.assertEqual(lane.trades[0]["entry_out_amount"], 100_000_000_000)

        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(scenario(tmp))
            rows = [
                json.loads(line)
                for line in (Path(tmp) / "quotes.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
            ]
            self.assertEqual(
                [row["kind"] for row in rows], ["entry", "roundtrip", "exit"]
            )
            self.assertTrue(all(row["ok"] for row in rows))

    def test_pause_blocks_new_entries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = LaneConfig(run_dir=Path(tmp), record_filters=False)
            lane = StreamMigrateLane(config, {})
            lane.paused = True
            lane.handle_raw(json.dumps(migrate()))
            self.assertNotIn("MINT", lane.pending)
            self.assertEqual(lane.skips["paused"], 1)


class QuoteGuardTests(unittest.TestCase):
    """v3 rejects void or off-market buy routes before they can fill."""

    def _lane(self, tmp: str, quotes, **overrides) -> StreamMigrateLane:
        config = LaneConfig(
            run_dir=Path(tmp),
            record_filters=False,
            quote_checks=True,
            entry_quote_required=True,
            quote_timeout_s=0.2,
            max_entry_price_impact_pct=25.0,
            max_entry_price_gap=3.0,
            **overrides,
        )
        lane = StreamMigrateLane(config, {})
        lane.quotes = quotes  # type: ignore[assignment]
        return lane

    @staticmethod
    def _pending() -> PendingEntry:
        return PendingEntry(
            mint="MINT",
            trigger_ts=1_000_000,
            expires_ts=1_000_000,
            liquidity_sol=40.0,
            pool="pump-amm",
            mcap_sol=None,
        )

    def _reject(self, **quote_overrides) -> str | None:
        row = {"ok": True, "price_sol": 1e-6, "price_impact_pct": -1.0}
        row.update(quote_overrides)
        with tempfile.TemporaryDirectory() as tmp:
            lane = self._lane(tmp, None)
            return lane._entry_quote_rejection(row, 1e-6)

    def test_void_impact_is_rejected(self) -> None:
        self.assertEqual(
            self._reject(price_impact_pct=-100.0), "entry_quote_impact"
        )

    def test_impact_below_the_ceiling_passes(self) -> None:
        self.assertIsNone(self._reject(price_impact_pct=-11.0))

    def test_off_market_quote_is_rejected_both_ways(self) -> None:
        self.assertEqual(
            self._reject(price_sol=10e-6), "entry_quote_price_gap"
        )
        self.assertEqual(
            self._reject(price_sol=0.01e-6), "entry_quote_price_gap"
        )

    def test_guarded_entry_does_not_open_and_is_counted(self) -> None:
        class VoidRoute:
            async def entry_quote(self, *args, **kwargs):
                return FillQuote(
                    price_sol=1e-6,
                    source="jupiter",
                    in_amount=100_000_000,
                    out_amount=1_000_000,
                    price_impact_pct=-100.0,
                )

        async def scenario(tmp: str) -> None:
            lane = self._lane(tmp, VoidRoute())
            pending = self._pending()
            lane.pending[pending.mint] = pending
            await lane._quoted_open(pending, 1_000_000, 1e-6)
            self.assertEqual(lane.positions, {})
            self.assertNotIn(pending.mint, lane.pending)
            self.assertEqual(lane.skips["entry_quote_impact"], 1)

        with tempfile.TemporaryDirectory() as tmp:
            asyncio.run(scenario(tmp))


class NotificationFormatTests(unittest.TestCase):
    def test_cash_balance_tracks_realised_pnl_and_open_notional(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lane = StreamMigrateLane(
                LaneConfig(run_dir=Path(tmp), record_filters=False), {}
            )
            self.assertAlmostEqual(lane.balance_sol(), 10.0)
            lane.trades.append({"pnl_sol": 0.02, "return_pct": 0.2})
            lane.positions["MINT"] = type(
                "P", (), {"notional_sol": 0.1, "mint": "MINT"}
            )()
            self.assertAlmostEqual(lane.balance_sol(), 9.92)
            self.assertAlmostEqual(lane.stats()["balance_sol"], 9.92)

    def test_open_and_close_messages_carry_the_quote_status(self) -> None:
        position = type(
            "P",
            (),
            {
                "mint": "MINTxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
                "pool": "pump-amm",
                "liquidity_sol": 40.0,
                "entry_px": 1.23e-6,
                "entry_ts": 1_000_100,
                "delay_ms": 120,
                "notional_sol": 0.1,
            },
        )()
        opened = format_open_message(
            position,
            {"ok": True, "ms": 210.0, "price_impact_pct": 0.4},
            open_count=1,
            max_open=10,
            balance_before=10.0,
            balance_after=9.9,
        )
        self.assertIn("POSITION OPENED", opened)
        self.assertIn("✅ routed · 210 ms", opened)
        self.assertIn("Balance** · `10.0000 → 9.9000 SOL`", opened)
        self.assertIn("solscan.io/token/MINT", opened)

        trade = {
            "mint": "MINTxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
            "pool": "pump-amm",
            "exit_reason": "horizon",
            "return_pct": 0.25,
            "pnl_sol": 0.02,
            "entry_ts": 1_000_000,
            "exit_ts": 1_060_000,
            "liquidity_sol": 40.0,
        }
        stats = {"closed": 1, "pnl_sol": 0.02, "win_rate": 1.0}
        closed = format_close_message(
            trade,
            stats=stats,
            open_count=0,
            balance_before=9.9,
            balance_after=10.02,
        )
        self.assertIn("POSITION CLOSED", closed)
        self.assertIn("Horizon mark", closed)
        self.assertIn("+25.0%", closed)
        self.assertIn("Balance** · `9.9000 → 10.0200 SOL`", closed)


class RecorderSamplingTests(unittest.TestCase):
    """CabalSpy bills per call, so sampling must actually skip the request."""

    def _run_recorder(self, sample: float) -> tuple[int, dict]:
        with tempfile.TemporaryDirectory() as tmp:
            config = LaneConfig(
                run_dir=Path(tmp),
                record_filters=True,
                cabalspy_sample=sample,
            )
            recorder = FilterRecorder(config, {})
            calls = {"cabalspy": 0}

            async def fake_rug(mint: str) -> dict:
                return {"ms": 1.0}

            async def fake_hel(mint: str) -> dict:
                return {"ms": 1.0}

            async def fake_cab(mint: str) -> dict:
                calls["cabalspy"] += 1
                return {"ms": 1.0}

            recorder._rugcheck = fake_rug  # type: ignore[assignment]
            recorder._helius = fake_hel  # type: ignore[assignment]
            recorder._cabalspy = fake_cab  # type: ignore[assignment]

            asyncio.run(recorder._run("MINT", 1, 40.0, "pump-amm"))
            asyncio.run(recorder.aclose())
            row = json.loads(
                (Path(tmp) / "filters.jsonl").read_text(encoding="utf-8")
            )
            return calls["cabalspy"], row

    def test_sample_zero_skips_cabalspy(self) -> None:
        calls, row = self._run_recorder(0.0)
        self.assertEqual(calls, 0)
        self.assertEqual(row["cabalspy"], {"skipped": "sampled_out"})
        self.assertEqual(row["rugcheck"], {"ms": 1.0})
        self.assertEqual(row["helius"], {"ms": 1.0})

    def test_sample_one_calls_cabalspy(self) -> None:
        calls, row = self._run_recorder(1.0)
        self.assertEqual(calls, 1)
        self.assertEqual(row["cabalspy"], {"ms": 1.0})


if __name__ == "__main__":
    unittest.main()
