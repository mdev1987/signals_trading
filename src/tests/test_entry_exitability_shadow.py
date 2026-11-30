"""Tests for Stage A shadow entry-exitability capture and its report."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from entry_exitability_shadow_report import (  # noqa: E402
    load_records,
    render_markdown,
    summarise,
)
from paper_bot.broker import BrokerConfig, PaperBroker  # noqa: E402
from paper_bot.engine import EngineConfig, PaperEngine  # noqa: E402
from paper_bot.entry_exitability import (  # noqa: E402
    STATUS_PASS,
    STATUS_REJECT_DUST,
    STATUS_REJECT_INVALID,
    STATUS_REJECT_NO_ROUTE,
    STATUS_REJECT_QUOTE_UNAVAILABLE,
    STATUS_REJECT_STALE,
    classify_quote_entry_exitability,
    min_output_amount_raw,
)
from paper_bot.entry_exitability_shadow import (  # noqa: E402
    RECORDS_FILE,
    ShadowCapture,
    ShadowCaptureConfig,
)
from paper_bot.history import MarketHistory  # noqa: E402
from paper_bot.live import LiveConfig, _recovery_fingerprint  # noqa: E402
from paper_bot.models import FillQuote, Signal, TradeEvent  # noqa: E402
from paper_bot.quotes import QuoteError  # noqa: E402
from paper_bot.signals import (  # noqa: E402
    SCANNER_ENTRY_EXITABILITY_V1_RULE,
    GateConfig,
)
from paper_bot.wallet import PaperWallet, WalletConfig  # noqa: E402

MINT = "So11111111111111111111111111111111111111112"
SIGNAL_TS = 1_800_000_000_000
NOW_MS = SIGNAL_TS
BUY_IN = 100_000_000  # 0.1 SOL in lamports


class QuoteClassifierTests(unittest.TestCase):
    def test_exactly_one_percent_is_dust(self) -> None:
        verdict = classify_quote_entry_exitability(
            buy_in_raw=BUY_IN, sell_out_raw=1_000_000
        )
        self.assertEqual(verdict.status, STATUS_REJECT_DUST)

    def test_just_above_one_percent_passes(self) -> None:
        verdict = classify_quote_entry_exitability(
            buy_in_raw=BUY_IN, sell_out_raw=1_000_001
        )
        self.assertEqual(verdict.status, STATUS_PASS)

    def test_conservative_min_output_is_used(self) -> None:
        verdict = classify_quote_entry_exitability(
            buy_in_raw=BUY_IN,
            sell_out_raw=90_000_000,
            sell_min_out_raw=500_000,
        )
        self.assertEqual(verdict.status, STATUS_REJECT_DUST)
        self.assertIsNotNone(verdict.ratio)
        self.assertLess(verdict.ratio_conservative or 0, 0.01)

    def test_stale_boundary_is_exact(self) -> None:
        at_limit = classify_quote_entry_exitability(
            buy_in_raw=BUY_IN, sell_out_raw=90_000_000, pair_elapsed_ms=3_000
        )
        over_limit = classify_quote_entry_exitability(
            buy_in_raw=BUY_IN, sell_out_raw=90_000_000, pair_elapsed_ms=3_001
        )
        self.assertEqual(at_limit.status, STATUS_PASS)
        self.assertEqual(over_limit.status, STATUS_REJECT_STALE)

    def test_negative_pair_elapsed_is_stale(self) -> None:
        verdict = classify_quote_entry_exitability(
            buy_in_raw=BUY_IN, sell_out_raw=90_000_000, pair_elapsed_ms=-1
        )
        self.assertEqual(verdict.status, STATUS_REJECT_STALE)

    def test_failure_mapping(self) -> None:
        self.assertEqual(
            classify_quote_entry_exitability(
                buy_in_raw=BUY_IN,
                sell_out_raw=None,
                sell_failed_reason="quote_no_route",
            ).status,
            STATUS_REJECT_NO_ROUTE,
        )
        self.assertEqual(
            classify_quote_entry_exitability(
                buy_in_raw=BUY_IN,
                sell_out_raw=None,
                sell_failed_reason="quote_timeout",
            ).status,
            STATUS_REJECT_QUOTE_UNAVAILABLE,
        )
        self.assertEqual(
            classify_quote_entry_exitability(
                buy_in_raw=BUY_IN,
                sell_out_raw=None,
                sell_failed_reason="quote_json",
            ).status,
            STATUS_REJECT_INVALID,
        )

    def test_missing_amounts_are_invalid_not_dust(self) -> None:
        verdict = classify_quote_entry_exitability(
            buy_in_raw=None, sell_out_raw=None
        )
        self.assertEqual(verdict.status, STATUS_REJECT_INVALID)

    def test_asset_mismatch_is_invalid(self) -> None:
        verdict = classify_quote_entry_exitability(
            buy_in_raw=BUY_IN,
            sell_out_raw=90_000_000,
            quote_asset_mismatch=True,
        )
        self.assertEqual(verdict.status, STATUS_REJECT_INVALID)

    def test_min_output_extraction(self) -> None:
        self.assertEqual(
            min_output_amount_raw({"otherAmountThreshold": "500000"}),
            500_000,
        )
        self.assertIsNone(min_output_amount_raw({"otherAmountThreshold": "x"}))
        self.assertIsNone(min_output_amount_raw(None))


class FakeQuotes:
    def __init__(
        self,
        *,
        buy_out: int = 1_000_000,
        sell_out: int = 98_000_000,
        sell_min: int | None = None,
        buy_error: Exception | None = None,
        sell_error: Exception | None = None,
        buy_delay: float = 0.0,
        sell_delay: float = 0.0,
        concurrency_probe: dict[str, int] | None = None,
    ) -> None:
        self.buy_out = buy_out
        self.sell_out = sell_out
        self.sell_min = sell_min
        self.buy_error = buy_error
        self.sell_error = sell_error
        self.buy_delay = buy_delay
        self.sell_delay = sell_delay
        self.probe = concurrency_probe if concurrency_probe is not None else {}
        self.in_flight = 0
        self.max_in_flight = 0
        self.sell_amounts: list[int] = []
        self.entry_calls = 0
        self.sell_calls = 0

    def _enter(self) -> None:
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)

    def _exit(self) -> None:
        self.in_flight -= 1

    async def entry_quote(
        self,
        mint: str,
        notional_sol: float,
        reference_price_sol: float | None,
        *,
        decimals: int | None = None,
    ) -> FillQuote:
        self.entry_calls += 1
        self._enter()
        try:
            if self.buy_delay:
                await asyncio.sleep(self.buy_delay)
            if self.buy_error is not None:
                raise self.buy_error
            return FillQuote(
                price_sol=notional_sol / (self.buy_out / 10**6),
                source="test",
                in_amount=int(notional_sol * 1_000_000_000),
                out_amount=self.buy_out,
                quoted_at_ms=NOW_MS,
                latency_ms=1,
                raw={"outAmount": str(self.buy_out)},
            )
        finally:
            self._exit()

    async def sell_quote_raw(
        self,
        mint: str,
        amount_raw: int,
        *,
        decimals: int | None = None,
        action: str = "preflight",
    ) -> FillQuote:
        self.sell_calls += 1
        self.sell_amounts.append(amount_raw)
        self._enter()
        try:
            if self.sell_delay:
                await asyncio.sleep(self.sell_delay)
            if self.sell_error is not None:
                raise self.sell_error
            raw = {"outAmount": str(self.sell_out)}
            if self.sell_min is not None:
                raw["otherAmountThreshold"] = str(self.sell_min)
            return FillQuote(
                price_sol=0.01,
                source="test",
                in_amount=amount_raw,
                out_amount=self.sell_out,
                quoted_at_ms=NOW_MS + 10,
                latency_ms=2,
                raw=raw,
            )
        finally:
            self._exit()

    async def exit_quote(
        self,
        mint: str,
        size_tokens: float,
        reference_price_sol: float | None,
        *,
        decimals: int | None = None,
        action: str = "exit",
    ) -> FillQuote:
        raise AssertionError("exit_quote must not be used when sell_quote_raw exists")


async def _wait_for_observation(
    path: Path, *, timeout: float = 2.0
) -> dict[str, object]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            records = load_records(path)
            for record in records:
                if record.get("record_type") == "observation":
                    return record
        await asyncio.sleep(0.01)
    raise AssertionError(f"no observation written to {path}")


class ShadowCaptureTests(unittest.IsolatedAsyncioTestCase):
    async def test_exact_buy_output_is_the_sell_input(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            quotes = FakeQuotes(buy_out=123_456_789)
            shadow = ShadowCapture(
                ShadowCaptureConfig(
                    directory=Path(tmp), max_concurrency=1, quote_timeout_ms=2_000
                ),
                quotes,
            )
            await shadow.enqueue(
                rule=SCANNER_ENTRY_EXITABILITY_V1_RULE,
                mint=MINT,
                signal_ts_ms=SIGNAL_TS,
                decision_ts_ms=NOW_MS,
                attempt=1,
                notional_sol=0.1,
                reference_price_sol=0.01,
                decimals=6,
            )
            record = await _wait_for_observation(
                Path(tmp) / RECORDS_FILE
            )
            await shadow.close(timeout_s=1.0)
            self.assertEqual(quotes.sell_amounts, [123_456_789])
            self.assertEqual(record["sell_input_amount"], 123_456_789)
            self.assertEqual(record["buy_input_amount"], BUY_IN)
            self.assertEqual(record["gate_classification"], STATUS_PASS)
            self.assertFalse(record["would_reject"])

    async def test_enqueue_does_not_wait_for_quote(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            quotes = FakeQuotes(buy_delay=10.0)
            shadow = ShadowCapture(
                ShadowCaptureConfig(
                    directory=Path(tmp),
                    max_concurrency=1,
                    quote_timeout_ms=50,
                ),
                quotes,
            )
            started = time.monotonic()
            observation_id = await asyncio.wait_for(
                shadow.enqueue(
                    rule=SCANNER_ENTRY_EXITABILITY_V1_RULE,
                    mint=MINT,
                    signal_ts_ms=SIGNAL_TS,
                    decision_ts_ms=NOW_MS,
                    attempt=1,
                    notional_sol=0.1,
                    reference_price_sol=0.01,
                    decimals=6,
                ),
                timeout=0.5,
            )
            elapsed = time.monotonic() - started
            self.assertIsNotNone(observation_id)
            self.assertLess(elapsed, 0.5)
            await shadow.close(timeout_s=0.0)

    async def test_timeout_is_unavailable_never_dust(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            quotes = FakeQuotes(buy_delay=1.0)
            shadow = ShadowCapture(
                ShadowCaptureConfig(
                    directory=Path(tmp),
                    max_concurrency=1,
                    quote_timeout_ms=50,
                ),
                quotes,
            )
            await shadow.enqueue(
                rule=SCANNER_ENTRY_EXITABILITY_V1_RULE,
                mint=MINT,
                signal_ts_ms=SIGNAL_TS,
                decision_ts_ms=NOW_MS,
                attempt=1,
                notional_sol=0.1,
                reference_price_sol=0.01,
                decimals=6,
            )
            record = await _wait_for_observation(Path(tmp) / RECORDS_FILE)
            await shadow.close(timeout_s=1.0)
            self.assertEqual(
                record["gate_classification"],
                STATUS_REJECT_QUOTE_UNAVAILABLE,
            )
            self.assertEqual(record["buy_status"], "unavailable")
            self.assertIsNone(record["sell_status"])
            self.assertIsNone(record["sell_expected_output"])
            self.assertNotEqual(
                record["gate_classification"], STATUS_REJECT_DUST
            )

    async def test_no_route_is_not_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            quotes = FakeQuotes(
                sell_error=QuoteError("quote_no_route", "no route")
            )
            shadow = ShadowCapture(
                ShadowCaptureConfig(
                    directory=Path(tmp), max_concurrency=1, quote_timeout_ms=2_000
                ),
                quotes,
            )
            await shadow.enqueue(
                rule=SCANNER_ENTRY_EXITABILITY_V1_RULE,
                mint=MINT,
                signal_ts_ms=SIGNAL_TS,
                decision_ts_ms=NOW_MS,
                attempt=1,
                notional_sol=0.1,
                reference_price_sol=0.01,
                decimals=6,
            )
            record = await _wait_for_observation(Path(tmp) / RECORDS_FILE)
            await shadow.close(timeout_s=1.0)
            self.assertEqual(
                record["gate_classification"], STATUS_REJECT_NO_ROUTE
            )
            self.assertEqual(record["sell_status"], "no_route")
            self.assertEqual(record["buy_status"], "valid")

    async def test_bounded_concurrency(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            quotes = FakeQuotes(buy_delay=0.05, buy_out=1_000_000)
            shadow = ShadowCapture(
                ShadowCaptureConfig(
                    directory=Path(tmp), max_concurrency=1, quote_timeout_ms=2_000
                ),
                quotes,
            )
            for attempt in range(5):
                await shadow.enqueue(
                    rule=SCANNER_ENTRY_EXITABILITY_V1_RULE,
                    mint=MINT,
                    signal_ts_ms=SIGNAL_TS,
                    decision_ts_ms=NOW_MS,
                    attempt=attempt,
                    notional_sol=0.1,
                    reference_price_sol=0.01,
                    decimals=6,
                )
            for _ in range(200):
                if len(load_records(Path(tmp) / RECORDS_FILE)) >= 5:
                    break
                await asyncio.sleep(0.02)
            await shadow.close(timeout_s=2.0)
            self.assertLessEqual(quotes.max_in_flight, 1)

    async def test_dedup_same_attempt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            quotes = FakeQuotes()
            shadow = ShadowCapture(
                ShadowCaptureConfig(directory=Path(tmp), max_concurrency=1),
                quotes,
            )
            first = await shadow.enqueue(
                rule=SCANNER_ENTRY_EXITABILITY_V1_RULE,
                mint=MINT,
                signal_ts_ms=SIGNAL_TS,
                decision_ts_ms=NOW_MS,
                attempt=1,
                notional_sol=0.1,
                reference_price_sol=0.01,
                decimals=6,
            )
            second = await shadow.enqueue(
                rule=SCANNER_ENTRY_EXITABILITY_V1_RULE,
                mint=MINT,
                signal_ts_ms=SIGNAL_TS,
                decision_ts_ms=NOW_MS,
                attempt=1,
                notional_sol=0.1,
                reference_price_sol=0.01,
                decimals=6,
            )
            await shadow.close(timeout_s=1.0)
            self.assertIsNotNone(first)
            self.assertIsNone(second)
            self.assertEqual(shadow.health()["dropped_duplicate"], 1)
            observations = [
                r
                for r in load_records(Path(tmp) / RECORDS_FILE)
                if r.get("record_type") == "observation"
            ]
            self.assertEqual(len(observations), 1)

    async def test_recovery_marks_started_without_result_incomplete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / RECORDS_FILE
            path.write_text(
                json.dumps(
                    {
                        "record_type": "started",
                        "observation_id": "orphan",
                        "candidate_id": "c",
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            shadow = ShadowCapture(
                ShadowCaptureConfig(directory=Path(tmp), max_concurrency=1),
                FakeQuotes(),
            )
            await shadow.close(timeout_s=0.1)
            records = load_records(path)
            self.assertTrue(
                any(
                    r.get("record_type") == "incomplete"
                    and r.get("observation_id") == "orphan"
                    for r in records
                )
            )

    async def test_outcome_is_appended_separately(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            shadow = ShadowCapture(
                ShadowCaptureConfig(directory=Path(tmp), max_concurrency=1),
                FakeQuotes(),
            )
            observation_id = await shadow.enqueue(
                rule=SCANNER_ENTRY_EXITABILITY_V1_RULE,
                mint=MINT,
                signal_ts_ms=SIGNAL_TS,
                decision_ts_ms=NOW_MS,
                attempt=1,
                notional_sol=0.1,
                reference_price_sol=0.01,
                decimals=6,
            )
            assert observation_id is not None
            await shadow.record_outcome(
                observation_id, entered=True, reason="entered"
            )
            await shadow.close(timeout_s=1.0)
            records = load_records(Path(tmp) / RECORDS_FILE)
            outcomes = [
                r for r in records if r.get("record_type") == "outcome"
            ]
            self.assertEqual(len(outcomes), 1)
            self.assertTrue(outcomes[0]["actual_entry_taken"])

    def test_config_validation(self) -> None:
        with self.assertRaises(ValueError):
            ShadowCaptureConfig(directory=Path("/tmp/x"), max_concurrency=0)
        with self.assertRaises(ValueError):
            ShadowCaptureConfig(directory=Path("/tmp/x"), quote_timeout_ms=0)
        with self.assertRaises(ValueError):
            ShadowCaptureConfig(directory=Path("/tmp/x"), dust_ratio_max=0)


class EngineIsolationTests(unittest.IsolatedAsyncioTestCase):
    class EngineQuotes(FakeQuotes):
        async def sell_quote_raw(
            self,
            mint: str,
            amount_raw: int,
            *,
            decimals: int | None = None,
            action: str = "preflight",
        ) -> FillQuote:
            return await super().sell_quote_raw(
                mint, amount_raw, decimals=decimals, action=action
            )

    def make_engine(
        self,
        quotes: FakeQuotes,
        *,
        shadow_dir: Path | None,
        shadow: ShadowCapture | None = None,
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
                preflight_exit_route=False,
                horizon_ms=300_000,
                entry_exitability_shadow=shadow_dir is not None,
                entry_exitability_shadow_dir=shadow_dir,
            ),
            broker=broker,
            quotes=quotes,
            history=MarketHistory(),
            gate=GateConfig(rule=SCANNER_ENTRY_EXITABILITY_V1_RULE),
            store=None,
            shadow=shadow,
            clock=lambda: NOW_MS,
        )

    def signal(self) -> Signal:
        return Signal(
            token_address=MINT,
            signal_ts_ms=NOW_MS - 10_000,
            received_ts_ms=NOW_MS,
            channel="@test",
            message_id=1,
            network="solana",
            address_status="confirmed",
            address_type="mint",
            message_type="buy",
            is_buy_signal=True,
            is_confirmed_buy_signal=True,
            features={"dex": "Pumpfunamm", "liquidity_usd": 50_000.0},
        )

    async def enter(self, engine: PaperEngine) -> None:
        await engine.on_signal(self.signal())
        await engine.on_trade(
            TradeEvent(
                mint=MINT,
                timestamp_ms=NOW_MS,
                event_index=0,
                action="buy",
                price_sol=0.01,
                token_amount=100.0,
                quote_amount=1.0,
                quote_mint=MINT,
            ),
            await_actions=True,
        )

    async def test_shadow_does_not_change_entry_or_balance(self) -> None:
        baseline_quotes = FakeQuotes()
        baseline = self.make_engine(baseline_quotes, shadow_dir=None)
        await self.enter(baseline)
        baseline_balance = baseline.broker.wallet.sol_balance
        self.assertIn(MINT, baseline.positions)

        with tempfile.TemporaryDirectory() as tmp:
            quotes = FakeQuotes()
            watched = self.make_engine(quotes, shadow_dir=Path(tmp))
            await self.enter(watched)
            self.assertIn(MINT, watched.positions)
            self.assertEqual(
                watched.broker.wallet.sol_balance, baseline_balance
            )
            record = await _wait_for_observation(
                Path(tmp) / RECORDS_FILE
            )
            self.assertEqual(record["buy_status"], "valid")
            self.assertEqual(record["sell_status"], "valid")
            await watched.shadow.close(timeout_s=1.0)

    async def test_shadow_failure_cannot_block_entry(self) -> None:
        class BrokenShadow:
            async def enqueue(self, **kwargs: object) -> str:
                raise RuntimeError("shadow enqueue exploded")

            async def record_outcome(self, *args: object, **kwargs: object) -> None:
                raise RuntimeError("shadow outcome exploded")

            async def close(self, *args: object, **kwargs: object) -> None:
                return None

        quotes = FakeQuotes()
        engine = self.make_engine(
            quotes, shadow_dir=None, shadow=BrokenShadow()  # type: ignore[arg-type]
        )
        await self.enter(engine)
        self.assertIn(MINT, engine.positions)


class LiveConfigTests(unittest.TestCase):
    def _config(self, **overrides: object) -> LiveConfig:
        values: dict[str, object] = {
            "channels": ["@test"],
            "config_path": Path("config.ini"),
            "run_dir": Path("output/paper/run"),
            "rule": SCANNER_ENTRY_EXITABILITY_V1_RULE,
        }
        values.update(overrides)
        return LiveConfig(**values)  # type: ignore[arg-type]

    def test_shadow_mode_requires_the_experiment_lane(self) -> None:
        with self.assertRaises(ValueError) as caught:
            self._config(
                rule="scanner_pumpfun_amm", entry_exitability_mode="shadow"
            )
        self.assertIn("requires the pre-registered lane", str(caught.exception))

    def test_shadow_mode_is_accepted_for_the_experiment_lane(self) -> None:
        config = self._config(entry_exitability_mode="shadow")
        self.assertEqual(config.entry_exitability_mode, "shadow")

    def test_gate_mode_is_refused_until_stage_a_is_reviewed(self) -> None:
        with self.assertRaises(ValueError) as caught:
            self._config(entry_exitability_mode="gate")
        self.assertIn("Stage B", str(caught.exception))

    def test_frozen_thresholds_are_in_the_fingerprint(self) -> None:
        config = self._config(entry_exitability_mode="shadow")
        fingerprint = _recovery_fingerprint(
            config, config.rule, config.entry_mode
        )
        self.assertEqual(fingerprint["entry_exitability_mode"], "shadow")
        self.assertEqual(fingerprint["entry_exitability_dust_ratio_max"], 0.01)
        self.assertEqual(
            fingerprint["entry_exitability_max_pair_elapsed_ms"], 3_000
        )


class ReportTests(unittest.TestCase):
    def _records(self) -> list[dict[str, object]]:
        common = {
            "rule": SCANNER_ENTRY_EXITABILITY_V1_RULE,
            "liquidity_usd": 50_000.0,
            "mcap_usd": 120_000.0,
            "decision_timestamp": SIGNAL_TS,
            "pair_elapsed_ms": 120,
            "buy_quote_latency_ms": 80,
            "sell_quote_latency_ms": 40,
            "token_age_s": None,
        }
        return [
            {"record_type": "started", "observation_id": "a", "candidate_id": "a"},
            {"record_type": "started", "observation_id": "b", "candidate_id": "b"},
            {"record_type": "started", "observation_id": "c", "candidate_id": "c"},
            {
                "record_type": "observation",
                "observation_id": "a",
                "candidate_id": "a",
                "buy_status": "valid",
                "sell_status": "valid",
                "gate_classification": STATUS_PASS,
                "exitability_ratio": 0.98,
                "exitability_ratio_conservative": 0.97,
                "would_reject": False,
                **common,
            },
            {
                "record_type": "observation",
                "observation_id": "b",
                "candidate_id": "b",
                "buy_status": "valid",
                "sell_status": "valid",
                "gate_classification": STATUS_REJECT_DUST,
                "exitability_ratio": 0.01,
                "exitability_ratio_conservative": 0.01,
                "would_reject": True,
                **common,
            },
            {
                "record_type": "observation",
                "observation_id": "c",
                "candidate_id": "c",
                "buy_status": "unavailable",
                "sell_status": None,
                "gate_classification": STATUS_REJECT_QUOTE_UNAVAILABLE,
                "exitability_ratio": None,
                "would_reject": True,
                "buy_error": "quote_timeout",
                **common,
            },
            {
                "record_type": "outcome",
                "observation_id": "b",
                "actual_entry_taken": True,
                "actual_entry_reason": "entered",
            },
            {
                "record_type": "incomplete",
                "observation_id": "d",
                "reason": "restart_before_quote_completed",
            },
        ]

    def test_summary_counts_and_report_render(self) -> None:
        summary = summarise(self._records(), target_observations=2)
        self.assertEqual(summary["counts"]["observations"], 3)
        self.assertEqual(summary["counts"]["paired_valid"], 2)
        self.assertEqual(summary["counts"]["incomplete"], 1)
        self.assertAlmostEqual(
            summary["coverage"]["paired_over_started"], 2 / 3
        )
        self.assertEqual(summary["ratios"]["dust_count"], 1)
        self.assertEqual(
            summary["classifications"]["all_observations"][
                STATUS_REJECT_QUOTE_UNAVAILABLE
            ],
            1,
        )
        markdown = render_markdown(summary)
        self.assertIn("Entry-exitability Stage A report", markdown)
        self.assertIn("REJECT_DUST", markdown)
        self.assertIn("quote_timeout", markdown)

    def test_load_records_skips_bad_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / RECORDS_FILE
            path.write_text(
                json.dumps({"record_type": "started"}) + "\nnot json\n",
                encoding="utf-8",
            )
            self.assertEqual(len(load_records(path)), 1)


if __name__ == "__main__":
    unittest.main()
