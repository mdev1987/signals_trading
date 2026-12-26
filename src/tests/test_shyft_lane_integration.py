"""Integration tests for the measurement-only Shyft observer in the paper lane."""

from __future__ import annotations

import asyncio
import base64
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

import httpx

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from paper_bot.shyft_probe import (  # noqa: E402
    DEFAULT_TAKER,
    PaperShyftProbe,
    PaperShyftProbeConfig,
)
from paper_bot.shyft_simulation import (  # noqa: E402
    OUTPUT_FILENAME,
    ObserverLifecycleState,
    ShyftSimulationConfig,
    ShyftSimulationObserver,
)
from stream_migrate_lane import (  # noqa: E402
    LaneConfig,
    PendingEntry,
    StreamMigrateLane,
)

SHYFT_SECRET = "shyft-secret-integration"
JUPITER_SECRET = "jupiter-secret-integration"
MINT = "MintIntegration1111111111111111111111111111111"
TX_BYTES = b"\x01\x00unsigned-integration-transaction"
TX_B64 = base64.b64encode(TX_BYTES).decode()
ENTRY_QUOTE = {
    "ok": True,
    "in_amount": 100_000_000,
    "out_amount": 123_456_789,
    "price_sol": 1e-6,
    "price_impact_pct": -1.25,
    "slippage_bps": 75,
    "router": "metis",
    "request_id": "quote-req-1",
    "route_plan": [{"label": "pump-amm", "bps": 10_000}],
}


def _paper_config(tmp: str, **overrides: object) -> LaneConfig:
    values: dict[str, object] = {
        "run_dir": Path(tmp),
        "record_filters": False,
        "quote_checks": False,
        "entry_quote_required": True,
        "quote_timeout_s": 0.5,
        "horizon_ms": 60_000,
        "freshness_ms": 60_000,
    }
    values.update(overrides)
    return LaneConfig(**values)  # type: ignore[arg-type]


def _pending(entry_ts: int = 1_000_100) -> PendingEntry:
    return PendingEntry(
        mint=MINT,
        trigger_ts=1_000_000,
        expires_ts=entry_ts + 5_000,
        liquidity_sol=40.0,
        pool="pump-amm",
        mcap_sol=200.0,
        quote_mint="So11111111111111111111111111111111111111112",
        pool_id="POOL",
        pool_fee_rate=0.0025,
        accepted_pool_id="POOL",
        accepted_pool_locked=True,
    )


class FakeProbe:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[dict[str, object]] = []
        self.closed = False
        self.close_calls = 0
        self.health_calls = 0

    def schedule_entry(self, **kwargs: object) -> bool:
        if self.error is not None:
            raise self.error
        self.calls.append(kwargs)
        return True

    async def close(self) -> None:
        self.close_calls += 1
        self.closed = True

    def health(self) -> dict[str, int]:
        self.health_calls += 1
        return {"probe": 1}


class FakeObserver:
    def __init__(
        self,
        *,
        events: list[str] | None = None,
        close_error: Exception | None = None,
    ) -> None:
        self.events = events if events is not None else []
        self.close_error = close_error
        self.closed = False
        self.close_calls = 0
        self.health_calls = 0

    async def close(self) -> None:
        self.close_calls += 1
        self.events.append("observer")
        self.closed = True
        if self.close_error is not None:
            raise self.close_error

    def health(self) -> dict[str, int]:
        self.health_calls += 1
        return {"observer": 1}


class LaneObserverWiringTests(unittest.TestCase):
    def test_observer_is_disabled_by_default_and_with_explicit_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lane = StreamMigrateLane(_paper_config(tmp), {})
            self.assertIsNone(lane.shyft_simulation)
            self.assertIsNone(lane.shyft_probe)
            self.assertFalse((Path(tmp) / OUTPUT_FILENAME).exists())

            lane_zero = StreamMigrateLane(
                _paper_config(tmp),
                {
                    "SHYFT_SIMULATION_ENABLED": "0",
                    "SHYFT_RPC_URL": (
                        f"https://rpc.shyft.to?api_key={SHYFT_SECRET}"
                    ),
                },
            )
            self.assertIsNone(lane_zero.shyft_simulation)
            self.assertIsNone(lane_zero.shyft_probe)

    def test_enabled_observer_wires_run_dir_and_does_not_change_fingerprint(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            baseline = StreamMigrateLane(_paper_config(tmp), {})
            env = {
                "SHYFT_SIMULATION_ENABLED": "1",
                "SHYFT_RPC_URL": (
                    f"https://rpc.shyft.to?api_key={SHYFT_SECRET}"
                ),
                "JUPITER_API_KEY": JUPITER_SECRET,
            }
            lane = StreamMigrateLane(_paper_config(tmp), env)
            self.assertIsNotNone(lane.shyft_simulation)
            assert lane.shyft_simulation is not None
            assert lane.shyft_probe is not None
            self.assertEqual(
                lane.shyft_simulation.output_path,
                Path(tmp) / OUTPUT_FILENAME,
            )
            self.assertEqual(lane.shyft_probe.config.taker, DEFAULT_TAKER)
            self.assertEqual(
                lane.shyft_probe.config.jupiter_api_key, JUPITER_SECRET
            )
            self.assertEqual(
                baseline.strategy_config(), lane.strategy_config()
            )
            self.assertNotIn(SHYFT_SECRET, repr(lane.shyft_simulation))
            self.assertNotIn(JUPITER_SECRET, repr(lane.shyft_probe.config))
            self.assertFalse((Path(tmp) / OUTPUT_FILENAME).exists())
            asyncio.run(lane.shyft_simulation.close())
            self.assertEqual(
                lane.shyft_simulation.lifecycle_state,
                ObserverLifecycleState.CLOSED,
            )

    def test_live_mode_never_creates_or_validates_shyft_observer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = LaneConfig(
                run_dir=Path(tmp),
                record_filters=False,
                mode="live",
                notional_sol=0.02,
                live_max_notional_sol=0.02,
                live_min_sol_reserve=0.05,
                live_max_daily_loss_sol=0.05,
                max_entry_price_impact_pct=10.0,
                min_liquidity_sol=30.0,
                horizon_ms=60_000,
                freshness_ms=60_000,
            )
            # Even malformed Shyft env must not affect live construction.
            lane = StreamMigrateLane(
                config,
                {
                    "SHYFT_SIMULATION_ENABLED": "1",
                    "SHYFT_RPC_URL": "not-a-url",
                },
            )
            self.assertIsNone(lane.shyft_simulation)
            self.assertIsNone(lane.shyft_probe)

    def test_invalid_paper_shyft_config_fails_startup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                StreamMigrateLane(
                    _paper_config(tmp),
                    {"SHYFT_SIMULATION_ENABLED": "1"},
                )


class LaneObserverHookTests(unittest.IsolatedAsyncioTestCase):
    async def test_open_schedules_entry_probe_with_quote_details(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lane = StreamMigrateLane(_paper_config(tmp), {})
            probe = FakeProbe()
            lane.shyft_probe = probe  # type: ignore[assignment]
            pending = _pending()
            lane.pending[pending.mint] = pending
            try:
                lane._open(
                    pending,
                    1_000_100,
                    1e-6,
                    entry_quote=dict(ENTRY_QUOTE),
                    entry_quote_attempts=2,
                )
                self.assertIn(MINT, lane.positions)
                self.assertEqual(len(probe.calls), 1)
                call = probe.calls[0]
                self.assertEqual(
                    call["observation_id"],
                    f"stream_migrate:{Path(tmp).name}:buy:{MINT}:1000100",
                )
                self.assertEqual(call["mint"], MINT)
                self.assertEqual(call["in_amount"], 100_000_000)
                self.assertEqual(call["slippage_bps"], 75)
                metadata = call["metadata"]
                assert isinstance(metadata, dict)
                self.assertEqual(metadata["lane"], "stream_migrate")
                self.assertEqual(
                    metadata["paper_fill_basis"],
                    "feed_print_mark_not_live_fill",
                )
                self.assertEqual(metadata["run_dir"], Path(tmp).name)
                self.assertEqual(metadata["entry_ts"], 1_000_100)
                self.assertEqual(metadata["trigger_ts"], 1_000_000)
                self.assertEqual(metadata["delay_ms"], 100)
                self.assertEqual(metadata["notional_sol"], 0.1)
                self.assertEqual(metadata["quote_in_amount"], 100_000_000)
                self.assertEqual(metadata["quote_out_amount"], 123_456_789)
                self.assertEqual(metadata["quote_price_sol"], 1e-6)
                self.assertEqual(metadata["quote_router"], "metis")
                self.assertEqual(metadata["quote_request_id"], "quote-req-1")
                self.assertEqual(metadata["quote_slippage_bps"], 75)
                self.assertEqual(metadata["entry_quote_attempts"], 2)
                self.assertEqual(metadata["entry_impact_pct"], -1.25)
                self.assertIs(metadata["entry_impact_fallback"], False)
            finally:
                await lane.shutdown()
            self.assertTrue(probe.closed)

    async def test_open_uses_notional_and_configured_slippage_fallbacks(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lane = StreamMigrateLane(
                _paper_config(tmp, quote_slippage_bps=120), {}
            )
            probe = FakeProbe()
            lane.shyft_probe = probe  # type: ignore[assignment]
            pending = _pending()
            lane.pending[pending.mint] = pending
            try:
                lane._open(
                    pending,
                    1_000_100,
                    1e-6,
                    entry_quote={
                        "ok": True,
                        "price_sol": 1e-6,
                    },
                )
            finally:
                await lane.shutdown()
            call = probe.calls[0]
            self.assertEqual(call["in_amount"], 100_000_000)
            self.assertEqual(call["slippage_bps"], 120)

    async def test_missing_or_rejected_entry_quote_never_schedules_probe(
        self,
    ) -> None:
        for row in (None, {"ok": False, "error": "quote_no_route"}):
            with self.subTest(row=row):
                with tempfile.TemporaryDirectory() as tmp:
                    lane = StreamMigrateLane(_paper_config(tmp), {})
                    probe = FakeProbe()
                    lane.shyft_probe = probe  # type: ignore[assignment]
                    pending = _pending()
                    lane.pending[pending.mint] = pending
                    try:
                        lane._open(pending, 1_000_100, 1e-6, entry_quote=row)
                    finally:
                        await lane.shutdown()
                    self.assertEqual(probe.calls, [])

    async def test_probe_failure_does_not_change_open_or_closed_trade(self) -> None:
        def run_lane(tmp: str, probe: FakeProbe | None) -> tuple[object, object, dict]:
            lane = StreamMigrateLane(_paper_config(tmp), {})
            if probe is not None:
                lane.shyft_probe = probe  # type: ignore[assignment]
            pending = _pending()
            lane.pending[pending.mint] = pending
            lane._open(
                pending,
                1_000_100,
                1e-6,
                entry_quote=dict(ENTRY_QUOTE),
                entry_quote_attempts=2,
            )
            position = lane.positions[MINT]
            lane._close(position, 2e-6, 1_060_100, "horizon")
            self.assertEqual(len(lane.trades), 1)
            return (
                position,
                dict(lane.trades[0]),
                lane.stats(),
            )

        with tempfile.TemporaryDirectory() as baseline_tmp, tempfile.TemporaryDirectory() as probe_tmp:
            baseline_pos, baseline_trade, baseline_stats = run_lane(
                baseline_tmp, None
            )
            probe = FakeProbe(error=RuntimeError("probe exploded"))
            probe_pos, probe_trade, probe_stats = run_lane(probe_tmp, probe)
            self.assertEqual(probe.close_calls, 0)
            self.assertEqual(baseline_pos, probe_pos)
            self.assertEqual(baseline_trade, probe_trade)
            baseline_stats.pop("started_at", None)
            probe_stats.pop("started_at", None)
            self.assertEqual(baseline_stats, probe_stats)
            self.assertGreater(baseline_trade["pnl_sol"], 0)

    async def test_shutdown_closes_probe_then_observer_and_survives_errors(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lane = StreamMigrateLane(_paper_config(tmp), {})
            events: list[str] = []
            probe = FakeProbe()
            observer = FakeObserver(events=events)

            async def probe_close() -> None:
                events.append("probe")
                probe.close_calls += 1
                probe.closed = True
                raise RuntimeError("probe close failed")

            probe.close = probe_close  # type: ignore[method-assign]
            lane.shyft_probe = probe  # type: ignore[assignment]
            lane.shyft_simulation = observer  # type: ignore[assignment]
            await lane.shutdown()
            self.assertEqual(events, ["probe", "observer"])
            self.assertTrue(probe.closed)
            self.assertTrue(observer.closed)
            self.assertEqual(probe.health_calls, 1)
            self.assertEqual(observer.health_calls, 1)

    async def test_shutdown_survives_observer_close_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lane = StreamMigrateLane(_paper_config(tmp), {})
            events: list[str] = []
            probe = FakeProbe()
            observer = FakeObserver(
                events=events, close_error=RuntimeError("observer close failed")
            )
            lane.shyft_probe = probe  # type: ignore[assignment]
            lane.shyft_simulation = observer  # type: ignore[assignment]
            await lane.shutdown()
            self.assertEqual(events, ["observer"])
            self.assertTrue(probe.closed)
            self.assertTrue(observer.closed)

    async def test_end_to_end_open_writes_shyft_simulation_record(self) -> None:
        sh_captured: dict[str, object] = {}
        jup_captured: dict[str, object] = {}

        def shyft_handler(request: httpx.Request) -> httpx.Response:
            sh_captured["url"] = str(request.url)
            sh_captured["body"] = json.loads(request.content)
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": {
                        "context": {"apiVersion": "2.3.3", "slot": 987},
                        "value": {
                            "err": None,
                            "logs": ["Program log: ok"],
                            "unitsConsumed": 42,
                        },
                    },
                },
            )

        def jupiter_handler(request: httpx.Request) -> httpx.Response:
            jup_captured["url"] = str(request.url)
            jup_captured["params"] = dict(request.url.params)
            jup_captured["api_key"] = request.headers.get("x-api-key")
            return httpx.Response(
                200,
                json={
                    "transaction": TX_B64,
                    "router": "metis",
                    "requestId": "order-req-1",
                    "inAmount": 100_000_000,
                    "outAmount": 222_333_444,
                    "errorCode": None,
                    "errorMessage": None,
                },
            )

        with tempfile.TemporaryDirectory() as tmp:
            sh_client = httpx.AsyncClient(
                transport=httpx.MockTransport(shyft_handler), timeout=1.0
            )
            jup_client = httpx.AsyncClient(
                transport=httpx.MockTransport(jupiter_handler), timeout=1.0
            )
            observer = ShyftSimulationObserver(
                ShyftSimulationConfig(
                    enabled=True,
                    endpoint=(
                        f"https://rpc.shyft.to?api_key={SHYFT_SECRET}"
                    ),
                    output_path=Path(tmp) / OUTPUT_FILENAME,
                    timeout_s=1.0,
                    drain_timeout_s=2.0,
                ),
                client=sh_client,
            )
            probe = PaperShyftProbe(
                PaperShyftProbeConfig(
                    taker=DEFAULT_TAKER,
                    jupiter_api_key=JUPITER_SECRET,
                    timeout_s=1.0,
                ),
                observer,
                client=jup_client,
            )
            lane = StreamMigrateLane(_paper_config(tmp), {})
            lane.shyft_simulation = observer
            lane.shyft_probe = probe
            pending = _pending()
            lane.pending[pending.mint] = pending
            try:
                lane._open(
                    pending,
                    1_000_100,
                    1e-6,
                    entry_quote=dict(ENTRY_QUOTE),
                    entry_quote_attempts=2,
                )
                output = Path(tmp) / OUTPUT_FILENAME
                deadline = time.monotonic() + 3.0
                rows: list[dict[str, object]] = []
                while time.monotonic() < deadline:
                    if output.exists():
                        rows = [
                            json.loads(line)
                            for line in output.read_text(
                                encoding="utf-8"
                            ).splitlines()
                            if line.strip()
                        ]
                        if rows:
                            break
                    await asyncio.sleep(0.01)
                await lane.shutdown()
                self.assertEqual(observer.lifecycle_state, ObserverLifecycleState.CLOSED)
                self.assertFalse(sh_client.is_closed)
                self.assertFalse(jup_client.is_closed)
            finally:
                await probe.close()
                await observer.close()
                await sh_client.aclose()
                await jup_client.aclose()

            self.assertEqual(len(rows), 1)
            row = rows[0]
            self.assertEqual(row["side"], "buy")
            self.assertEqual(row["mint"], MINT)
            self.assertEqual(row["transaction_source"], "jupiter_order_execute")
            self.assertEqual(row["simulation_status"], "success")
            self.assertEqual(row["transaction_bytes"], len(TX_BYTES))
            self.assertEqual(row["context_slot"], 987)
            metadata = row["metadata"]
            assert isinstance(metadata, dict)
            self.assertEqual(metadata["lane"], "stream_migrate")
            self.assertEqual(
                metadata["paper_fill_basis"], "feed_print_mark_not_live_fill"
            )
            self.assertEqual(metadata["taker"], DEFAULT_TAKER)
            self.assertEqual(metadata["quote_router"], "metis")
            self.assertEqual(metadata["quote_slippage_bps"], 75)
            self.assertIs(metadata["keyless_unsigned"], True)
            self.assertEqual(metadata["jupiter_request_id"], "order-req-1")

            self.assertEqual(jup_captured["api_key"], JUPITER_SECRET)
            params = jup_captured["params"]
            assert isinstance(params, dict)
            self.assertEqual(params["taker"], DEFAULT_TAKER)
            self.assertEqual(params["inputMint"], "So11111111111111111111111111111111111111112")
            self.assertEqual(params["outputMint"], MINT)
            self.assertEqual(params["amount"], "100000000")
            self.assertEqual(params["slippageBps"], "75")
            self.assertEqual(params["swapMode"], "ExactIn")

            body = sh_captured["body"]
            assert isinstance(body, dict)
            self.assertEqual(body["method"], "simulateTransaction")
            self.assertEqual(body["params"][0], TX_B64)
            self.assertEqual(sh_captured["url"], f"https://rpc.shyft.to?api_key={SHYFT_SECRET}")
            text = output.read_text(encoding="utf-8")
            self.assertNotIn(SHYFT_SECRET, text)
            self.assertNotIn(JUPITER_SECRET, text)
            # PnL/state are unchanged by the observation: the paper position
            # is still open, no trade was written, and the simulation file is
            # separate from trades.jsonl.
            state = json.loads((Path(tmp) / "state.json").read_text(encoding="utf-8"))
            closed_mints = {
                row.get("mint") for row in state.get("trades", [])
            }
            self.assertNotIn(MINT, closed_mints)
            self.assertEqual(len(lane.positions), 1)
            self.assertIn(MINT, lane.positions)
            self.assertEqual(lane.trades, [])


if __name__ == "__main__":
    unittest.main()
