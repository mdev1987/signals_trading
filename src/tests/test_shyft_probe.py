"""Tests for the measurement-only keyless Jupiter order probe."""

from __future__ import annotations

import ast
import asyncio
import base64
import os
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from paper_bot import shyft_probe  # noqa: E402
from paper_bot.models import WSOL_MINT  # noqa: E402
from paper_bot.shyft_probe import (  # noqa: E402
    DEFAULT_TAKER,
    TRANSACTION_SOURCE,
    PaperShyftProbe,
    PaperShyftProbeConfig,
)
from paper_bot.shyft_simulation import SimulationRequest  # noqa: E402

SECRET = "jup-secret-key-123"
MINT = "MintTest111111111111111111111111111111111111"
TX_BYTES = b"\x01\x00unsigned-paper-entry-transaction"
TX_B64 = base64.b64encode(TX_BYTES).decode()
OBSERVATION_ID = "stream_migrate:test:buy:MintTest111:1000000"


def _clean_env() -> dict[str, str]:
    return {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("SHYFT_", "JUPITER_"))
    }


def _payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "transaction": TX_B64,
        "router": "metis",
        "requestId": "req-1",
        "inAmount": 100_000_000,
        "outAmount": 123_456_789,
        "errorCode": None,
        "errorMessage": None,
    }
    payload.update(overrides)
    return payload


def _config(**overrides: object) -> PaperShyftProbeConfig:
    values: dict[str, object] = {
        "taker": DEFAULT_TAKER,
        "jupiter_api_key": SECRET,
        "timeout_s": 0.5,
    }
    values.update(overrides)
    return PaperShyftProbeConfig(**values)  # type: ignore[arg-type]


class FakeObserver:
    def __init__(
        self,
        *,
        enabled: bool = True,
        result: str | None = "obs-1",
        error: Exception | None = None,
    ) -> None:
        self.config = SimpleNamespace(enabled=enabled)
        self.result = result
        self.error = error
        self.calls: list[tuple[SimulationRequest, str | None]] = []

    async def enqueue(
        self,
        request: SimulationRequest,
        *,
        observation_id: str | None = None,
    ) -> str | None:
        if self.error is not None:
            raise self.error
        self.calls.append((request, observation_id))
        return self.result


async def _wait_idle(probe: PaperShyftProbe, *, timeout: float = 1.0) -> None:
    deadline = time.monotonic() + timeout
    while probe._pending and time.monotonic() < deadline:
        await asyncio.sleep(0.005)
    if probe._pending:
        raise AssertionError("probe tasks did not finish")


class PaperShyftProbeConfigTests(unittest.TestCase):
    def test_defaults_use_documented_public_taker_and_mask_api_key(self) -> None:
        with patch.dict(os.environ, _clean_env(), clear=True):
            config = PaperShyftProbeConfig.from_env({})
        self.assertEqual(config.taker, DEFAULT_TAKER)
        self.assertEqual(
            config.taker, "8tyAik6H5Xa8EKxf6xm1Lf6wpDzFa8WjQkUjr6zQ1tuc"
        )
        self.assertEqual(config.jupiter_base_url, "https://api.jup.ag/swap/v2")
        self.assertEqual(config.timeout_s, 8.0)
        self.assertEqual(config.jupiter_api_key, "")

        secret_config = _config(jupiter_api_key=SECRET)
        self.assertNotIn(SECRET, repr(secret_config))

    def test_public_taker_and_timeout_validation(self) -> None:
        with self.assertRaises(ValueError):
            _config(taker="")
        with self.assertRaises(ValueError):
            # A private key is much longer than a public Solana address.
            _config(taker="1" * 88)
        with self.assertRaises(ValueError):
            _config(taker="not a base58 address!")
        with self.assertRaises(ValueError):
            _config(timeout_s=0)
        with self.assertRaises(ValueError):
            _config(timeout_s=float("inf"))
        with self.assertRaises(ValueError):
            _config(max_pending=0)

    def test_env_taker_timeout_and_default(self) -> None:
        env = {
            "SHYFT_SIMULATION_TAKER": "9xQeWvG816bUx9EPjHmaT23yvVM2ZWbrrpZb9PusVFin",
            "SHYFT_SIMULATION_PROBE_TIMEOUT_S": "2.5",
            "JUPITER_API_KEY": SECRET,
        }
        with patch.dict(os.environ, _clean_env(), clear=True):
            config = PaperShyftProbeConfig.from_env(
                env, default_timeout_s=9.0
            )
        self.assertEqual(
            config.taker,
            "9xQeWvG816bUx9EPjHmaT23yvVM2ZWbrrpZb9PusVFin",
        )
        self.assertEqual(config.timeout_s, 2.5)
        self.assertEqual(config.jupiter_api_key, SECRET)
        self.assertNotIn(SECRET, repr(config))

        with patch.dict(os.environ, _clean_env(), clear=True):
            config = PaperShyftProbeConfig.from_env(
                {}, default_timeout_s=4.0
            )
        self.assertEqual(config.timeout_s, 4.0)

        with patch.dict(os.environ, _clean_env(), clear=True):
            with self.assertRaises(ValueError):
                PaperShyftProbeConfig.from_env(
                    {"SHYFT_SIMULATION_PROBE_TIMEOUT_S": "soon"}
                )


class PaperShyftProbeTests(unittest.IsolatedAsyncioTestCase):
    async def test_disabled_probe_does_not_spawn_or_fetch(self) -> None:
        observer = FakeObserver(enabled=False)
        probe = PaperShyftProbe(_config(), observer)  # type: ignore[arg-type]
        scheduled = probe.schedule_entry(
            observation_id=OBSERVATION_ID,
            mint=MINT,
            in_amount=100_000_000,
            slippage_bps=50,
        )
        await _wait_idle(probe)
        self.assertFalse(scheduled)
        self.assertEqual(observer.calls, [])
        self.assertEqual(probe.health(), {"skipped_disabled": 1})
        self.assertFalse(probe._pending)

    async def test_schedule_entry_fetches_keyless_order_and_enqueues(self) -> None:
        captured: dict[str, object] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["method"] = request.method
            captured["path"] = request.url.path
            captured["params"] = dict(request.url.params)
            captured["api_key"] = request.headers.get("x-api-key")
            return httpx.Response(200, json=_payload())

        client = httpx.AsyncClient(
            transport=httpx.MockTransport(handler), timeout=0.5
        )
        observer = FakeObserver(result="obs-success")
        ticks = iter([1_000, 2_000])
        probe = PaperShyftProbe(
            _config(),
            observer,  # type: ignore[arg-type]
            client=client,
            clock=lambda: next(ticks),
        )
        try:
            scheduled = probe.schedule_entry(
                observation_id=OBSERVATION_ID,
                mint=MINT,
                in_amount=100_000_000,
                slippage_bps=75,
                metadata={"lane": "stream_migrate", "entry_ts": 1_000_000},
            )
            self.assertTrue(scheduled)
            await _wait_idle(probe)
        finally:
            await probe.close()

        self.assertFalse(client.is_closed)
        await client.aclose()

        self.assertEqual(captured["method"], "GET")
        self.assertEqual(captured["path"], "/swap/v2/order")
        self.assertEqual(
            captured["params"],
            {
                "inputMint": WSOL_MINT,
                "outputMint": MINT,
                "amount": "100000000",
                "swapMode": "ExactIn",
                "slippageBps": "75",
                "taker": DEFAULT_TAKER,
            },
        )
        self.assertEqual(captured["api_key"], SECRET)
        self.assertEqual(len(observer.calls), 1)
        request, observation_id = observer.calls[0]
        self.assertIsInstance(request, SimulationRequest)
        self.assertEqual(observation_id, OBSERVATION_ID)
        self.assertEqual(request.transaction_b64, TX_B64)
        self.assertEqual(request.mint, MINT)
        self.assertEqual(request.side, "buy")
        self.assertEqual(request.transaction_source, TRANSACTION_SOURCE)
        metadata = request.metadata
        self.assertEqual(metadata["lane"], "stream_migrate")
        self.assertEqual(metadata["entry_ts"], 1_000_000)
        self.assertEqual(
            metadata["probe"], "stream_migrate_entry_keyless_jupiter_order"
        )
        self.assertIs(metadata["keyless_unsigned"], True)
        self.assertEqual(metadata["taker"], DEFAULT_TAKER)
        self.assertEqual(metadata["jupiter_order_requested_ms"], 1_000)
        self.assertEqual(metadata["jupiter_order_completed_ms"], 2_000)
        self.assertGreaterEqual(metadata["jupiter_order_latency_ms"], 0)
        self.assertEqual(metadata["jupiter_router"], "metis")
        self.assertEqual(metadata["jupiter_request_id"], "req-1")
        self.assertEqual(metadata["jupiter_in_amount"], 100_000_000)
        self.assertEqual(metadata["jupiter_out_amount"], 123_456_789)
        self.assertNotIn(SECRET, str(metadata))
        health = probe.health()
        self.assertEqual(health["scheduled"], 1)
        self.assertEqual(health["order_ok"], 1)
        self.assertEqual(health["enqueued"], 1)
        # The caller-provided client remains owned by the caller.
        self.assertTrue(probe._closed)

    async def test_invalid_arguments_and_no_loop_are_counted_not_raised(self) -> None:
        observer = FakeObserver()
        probe = PaperShyftProbe(_config(), observer)  # type: ignore[arg-type]
        invalid_calls = [
            {
                "observation_id": "",
                "mint": MINT,
                "in_amount": 1,
                "slippage_bps": 50,
            },
            {
                "observation_id": "id",
                "mint": "",
                "in_amount": 1,
                "slippage_bps": 50,
            },
            {
                "observation_id": "id",
                "mint": MINT,
                "in_amount": 0,
                "slippage_bps": 50,
            },
            {
                "observation_id": "id",
                "mint": MINT,
                "in_amount": -1,
                "slippage_bps": 50,
            },
            {
                "observation_id": "id",
                "mint": MINT,
                "in_amount": 1,
                "slippage_bps": -1,
            },
            {
                "observation_id": "id",
                "mint": MINT,
                "in_amount": 1,
                "slippage_bps": 10_001,
            },
            {
                "observation_id": "id",
                "mint": MINT,
                "in_amount": "bad",
                "slippage_bps": 50,
            },
            {
                "observation_id": "id",
                "mint": MINT,
                "in_amount": 1,
                "slippage_bps": 50,
                "metadata": object(),
            },
        ]
        for kwargs in invalid_calls:
            with self.subTest(kwargs=kwargs):
                self.assertFalse(probe.schedule_entry(**kwargs))  # type: ignore[arg-type]
        await _wait_idle(probe)
        self.assertEqual(probe.health().get("invalid_request"), len(invalid_calls))
        self.assertEqual(observer.calls, [])

    def test_schedule_outside_running_loop_is_counted_not_raised(self) -> None:
        no_loop = PaperShyftProbe(_config(), FakeObserver())  # type: ignore[arg-type]
        self.assertFalse(
            no_loop.schedule_entry(
                observation_id=OBSERVATION_ID,
                mint=MINT,
                in_amount=100_000_000,
                slippage_bps=50,
            )
        )
        self.assertEqual(no_loop.health().get("schedule_no_loop"), 1)
        self.assertFalse(no_loop._pending)

    async def test_provider_failures_are_counted_and_never_raise(self) -> None:
        cases: list[
            tuple[str, object, dict[str, int]]
        ] = []

        def http_error(request: httpx.Request) -> httpx.Response:
            return httpx.Response(502, text="upstream")

        cases.append(("http", http_error, {"order_http_error": 1}))

        def timeout(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("slow", request=request)

        cases.append(("timeout", timeout, {"order_timeout": 1}))

        def network(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        cases.append(("network", network, {"order_network_error": 1}))

        def bad_json(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="not-json")

        cases.append(("json", bad_json, {"order_invalid_response": 1}))

        def bad_payload(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=["not", "a", "dict"])

        cases.append(("payload", bad_payload, {"order_invalid_response": 1}))

        def no_tx(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "errorCode": 1,
                    "errorMessage": "Insufficient funds",
                    "transaction": "",
                },
            )

        cases.append(("no_tx", no_tx, {"order_no_transaction": 1}))

        def bad_tx(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=_payload(transaction="!!!"))

        cases.append(("bad_tx", bad_tx, {"order_invalid_transaction": 1}))

        for name, handler, expected in cases:
            with self.subTest(case=name):
                client = httpx.AsyncClient(
                    transport=httpx.MockTransport(handler), timeout=0.5
                )
                observer = FakeObserver()
                probe = PaperShyftProbe(
                    _config(),
                    observer,  # type: ignore[arg-type]
                    client=client,
                )
                try:
                    self.assertTrue(
                        probe.schedule_entry(
                            observation_id=OBSERVATION_ID,
                            mint=MINT,
                            in_amount=100_000_000,
                            slippage_bps=50,
                        )
                    )
                    await _wait_idle(probe)
                finally:
                    await probe.close()
                    await client.aclose()
                self.assertEqual(observer.calls, [])
                health = probe.health()
                for key, count in expected.items():
                    self.assertEqual(health.get(key), count, msg=name)
                self.assertEqual(health.get("scheduled"), 1)
                self.assertNotIn("probe_errors", health)

    async def test_observer_enqueue_failures_are_isolated(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=_payload())

        for name, observer, expected in [
            (
                "rejected",
                FakeObserver(result=None),
                {"enqueue_rejected": 1},
            ),
            (
                "error",
                FakeObserver(error=RuntimeError("observer down")),
                {"probe_errors": 1},
            ),
        ]:
            with self.subTest(case=name):
                client = httpx.AsyncClient(
                    transport=httpx.MockTransport(handler), timeout=0.5
                )
                probe = PaperShyftProbe(
                    _config(),
                    observer,  # type: ignore[arg-type]
                    client=client,
                )
                try:
                    self.assertTrue(
                        probe.schedule_entry(
                            observation_id=OBSERVATION_ID,
                            mint=MINT,
                            in_amount=100_000_000,
                            slippage_bps=50,
                        )
                    )
                    await _wait_idle(probe)
                finally:
                    await probe.close()
                    await client.aclose()
                health = probe.health()
                self.assertEqual(health.get("order_ok"), 1)
                for key, count in expected.items():
                    self.assertEqual(health.get(key), count, msg=name)

    async def test_pending_limit_is_bounded_and_close_cancels_work(self) -> None:
        started = asyncio.Event()
        release = asyncio.Event()

        async def handler(request: httpx.Request) -> httpx.Response:
            started.set()
            await release.wait()
            return httpx.Response(200, json=_payload())

        client = httpx.AsyncClient(
            transport=httpx.MockTransport(handler), timeout=10.0
        )
        observer = FakeObserver()
        probe = PaperShyftProbe(
            _config(max_pending=1),
            observer,  # type: ignore[arg-type]
            client=client,
        )
        try:
            first = probe.schedule_entry(
                observation_id="obs-1",
                mint=MINT,
                in_amount=100_000_000,
                slippage_bps=50,
            )
            await asyncio.wait_for(started.wait(), timeout=1.0)
            second = probe.schedule_entry(
                observation_id="obs-2",
                mint=MINT,
                in_amount=100_000_000,
                slippage_bps=50,
            )
            self.assertTrue(first)
            self.assertFalse(second)
            self.assertEqual(probe.health().get("dropped_pending_full"), 1)
            self.assertEqual(len(probe._pending), 1)

            begin = time.monotonic()
            await probe.close()
            self.assertLess(time.monotonic() - begin, 1.0)
            self.assertFalse(probe._pending)
            self.assertTrue(probe._closed)
            self.assertFalse(probe.enabled)
            self.assertFalse(
                probe.schedule_entry(
                    observation_id="obs-3",
                    mint=MINT,
                    in_amount=100_000_000,
                    slippage_bps=50,
                )
            )
            self.assertEqual(probe.health().get("skipped_disabled"), 1)
            # The external client is not closed by the probe.
            self.assertFalse(client.is_closed)
            # Cancelled before the order completed, so nothing was enqueued.
            self.assertEqual(observer.calls, [])
        finally:
            release.set()
            await client.aclose()

    async def test_close_closes_owned_client_and_swallows_errors(self) -> None:
        class FakeClient:
            def __init__(self) -> None:
                self.closed = False

            async def aclose(self) -> None:
                self.closed = True
                raise RuntimeError("close failed")

        client = FakeClient()
        with patch(
            "paper_bot.shyft_probe.httpx.AsyncClient", return_value=client
        ):
            probe = PaperShyftProbe(
                _config(), FakeObserver()  # type: ignore[arg-type]
            )
            self.assertIs(await probe._get_client(), client)
            await probe.close()
        self.assertTrue(client.closed)
        self.assertIsNone(probe._client)
        self.assertEqual(probe.health().get("close_errors"), 1)
        # Idempotent close.
        await probe.close()
        self.assertEqual(probe.health().get("close_errors"), 1)


class PaperShyftProbeIsolationTests(unittest.TestCase):
    def test_module_has_no_signing_wallet_or_broadcast_code(self) -> None:
        source = Path(shyft_probe.__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        for forbidden in (
            "solders",
            "wallet",
            "execution",
            "stream_migrate_lane",
            "base58",
        ):
            self.assertNotIn(forbidden, imported)
        for forbidden_text in (
            "SOLANA_PRIVATE_KEY",
            "Keypair",
            "sendTransaction",
            "sendRawTransaction",
            "sendBundle",
            "signTransaction",
        ):
            self.assertNotIn(forbidden_text, source)
        # Only the Jupiter order GET and observer enqueue are referenced.
        self.assertIn("f\"{self.config.jupiter_base_url}/order\"", source)
        self.assertIn("self.observer.enqueue", source)
