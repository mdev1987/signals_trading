"""Tests for the optional read-only Shyft simulateTransaction observer."""

from __future__ import annotations

import ast
import asyncio
import base64
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from paper_bot import shyft_simulation  # noqa: E402
from paper_bot.shyft_simulation import (  # noqa: E402
    DEFAULT_ENDPOINT,
    LATENCY_SCOPE,
    OUTPUT_FILENAME,
    SCHEMA,
    TRANSACTION_SOURCES,
    ObserverLifecycleState,
    ShyftSimulationConfig,
    ShyftSimulationObserver,
    SimulationRequest,
    _parse_transport_response,
)

SECRET = "test-secret-key-123"
TX_BYTES = b"\x01\x00unsigned-paper-transaction"
TX_B64 = base64.b64encode(TX_BYTES).decode()
MINT = "MintTest111111111111111111111111111111111111"
SLOT = 123_456_789


def _success_payload() -> dict[str, object]:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "context": {"apiVersion": "2.3.3", "slot": SLOT},
            "value": {
                "accounts": None,
                "err": None,
                "innerInstructions": [{"index": 0, "instructions": []}],
                "loadedAccountsDataSize": 413,
                "logs": [
                    "Program log: Instruction: Transfer",
                    "Program success",
                ],
                "postTokenBalances": [
                    {"accountIndex": 2, "mint": MINT, "uiTokenAmount": {"amount": "7"}}
                ],
                "preTokenBalances": [
                    {"accountIndex": 2, "mint": MINT, "uiTokenAmount": {"amount": "5"}}
                ],
                "replacementBlockhash": {
                    "blockhash": "Hash111",
                    "lastValidBlockHeight": 100,
                },
                "returnData": {"data": ["", "base64"], "programId": "P"},
                "unitsConsumed": 1_714,
            },
        },
    }


def _clean_env() -> dict[str, str]:
    return {key: value for key, value in os.environ.items() if not key.startswith("SHYFT_")}


def _make_config(tmp: str, **overrides: object) -> ShyftSimulationConfig:
    values: dict[str, object] = {
        "enabled": True,
        "endpoint": DEFAULT_ENDPOINT,
        "api_key": SECRET,
        "output_path": Path(tmp) / OUTPUT_FILENAME,
        "timeout_s": 1.0,
        "drain_timeout_s": 1.0,
    }
    values.update(overrides)
    return ShyftSimulationConfig(**values)  # type: ignore[arg-type]


def _make_request(**overrides: object) -> SimulationRequest:
    values: dict[str, object] = {
        "transaction_b64": TX_B64,
        "mint": MINT,
        "side": "buy",
        "transaction_source": "jupiter_order_execute",
        "metadata": {"candidate_id": "candidate-1"},
    }
    values.update(overrides)
    return SimulationRequest(**values)  # type: ignore[arg-type]


def _read_records(path: Path) -> list[dict[str, object]]:
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


async def _wait_for_records(
    path: Path, count: int, *, timeout: float = 2.0
) -> list[dict[str, object]]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            try:
                records = _read_records(path)
            except ValueError:
                records = []
            if len(records) >= count:
                return records
        await asyncio.sleep(0.01)
    raise AssertionError(f"expected {count} records in {path}")


class ShyftConfigTests(unittest.TestCase):
    def test_default_is_disabled_and_has_no_key_requirement(self) -> None:
        with patch.dict(os.environ, _clean_env(), clear=True):
            config = ShyftSimulationConfig.from_env({})
        self.assertFalse(config.enabled)
        self.assertEqual(config.endpoint, DEFAULT_ENDPOINT)
        self.assertEqual(config.output_path, Path(OUTPUT_FILENAME))
        self.assertNotIn("api_key", config.request_config())
        self.assertNotIn("lamports", json.dumps(config.request_config()))

    def test_enabled_requires_api_key(self) -> None:
        with self.assertRaises(ValueError):
            ShyftSimulationConfig(enabled=True)

    def test_conflicting_blockhash_flags_rejected(self) -> None:
        with self.assertRaises(ValueError):
            ShyftSimulationConfig(
                enabled=True,
                api_key="k",
                replace_recent_blockhash=True,
                sig_verify=True,
            )

    def test_endpoint_key_is_extracted_masked_and_used(self) -> None:
        url_key = "url-embedded-secret-456"
        env = {
            "SHYFT_RPC_URL": f"https://rpc.shyft.to/?api_key={url_key}&region=eu",
            "SHYFT_SIMULATION_ENABLED": "1",
            "SHYFT_SIMULATION_ACCOUNTS": "Addr111, Addr222",
        }
        with patch.dict(os.environ, _clean_env(), clear=True):
            config = ShyftSimulationConfig.from_env(env)
        self.assertTrue(config.enabled)
        self.assertEqual(config.endpoint, env["SHYFT_RPC_URL"])
        self.assertEqual(config.public_endpoint, "https://rpc.shyft.to/?region=eu")
        self.assertIn(url_key, config.secret_values)
        self.assertIn(f"api_key={url_key}", config.request_endpoint())
        self.assertNotIn(url_key, repr(config))
        self.assertNotIn(url_key, json.dumps(config.request_config()))
        accounts = config.request_config()["accounts"]
        self.assertEqual(accounts["addresses"], ["Addr111", "Addr222"])

    def test_sim_config_fields_match_standard_request_example(self) -> None:
        config = ShyftSimulationConfig(
            enabled=True,
            api_key=SECRET,
            commitment="confirmed",
            replace_recent_blockhash=True,
            sig_verify=False,
            inner_instructions=True,
            min_context_slot=55,
        )
        self.assertEqual(
            config.request_config(),
            {
                "encoding": "base64",
                "commitment": "confirmed",
                "replaceRecentBlockhash": True,
                "sigVerify": False,
                "innerInstructions": True,
                "minContextSlot": 55,
            },
        )
        self.assertNotIn("lamports", config.request_config())
        self.assertNotIn("api_key", config.request_config())

    def test_simulation_request_validation(self) -> None:
        with self.assertRaises(ValueError):
            _make_request(transaction_b64="not base64!!!")
        with self.assertRaises(ValueError):
            _make_request(transaction_b64="")
        with self.assertRaises(ValueError):
            _make_request(side="hold")
        with self.assertRaises(ValueError):
            _make_request(transaction_source="unsupported")
        with self.assertRaises(ValueError):
            _make_request(metadata=["not", "a", "dict"])
        request = _make_request(transaction_source="pumpapi_local_transaction")
        self.assertEqual(request.transaction_bytes, len(TX_BYTES))
        self.assertIn("jupiter_order_execute", TRANSACTION_SOURCES)

    def test_config_bool_partitions(self) -> None:
        with self.assertRaises(ValueError):
            ShyftSimulationConfig(
                enabled=True, api_key="k", output_path=Path("/tmp/x"), timeout_s=0
            )
        with self.assertRaises(ValueError):
            ShyftSimulationConfig(
                enabled=True, api_key="k", commitment="bogus"
            )


class ShyftResponseParserTests(unittest.TestCase):
    def test_success_extracts_required_fields(self) -> None:
        fields = _parse_transport_response(200, json.dumps(_success_payload()))
        self.assertEqual(fields["simulation_status"], "success")
        self.assertIsNone(fields["simulation_error"])
        self.assertEqual(fields["context_slot"], SLOT)
        self.assertEqual(fields["units_consumed"], 1_714)
        self.assertEqual(len(fields["simulation_logs"]), 2)
        self.assertEqual(len(fields["pre_token_balances"]), 1)
        self.assertEqual(len(fields["post_token_balances"]), 1)
        self.assertEqual(fields["loaded_accounts_data_size"], 413)
        self.assertEqual(fields["replacement_blockhash"]["blockhash"], "Hash111")

    def test_failed_simulation_and_rpc_error_are_distinct(self) -> None:
        payload = _success_payload()
        payload["result"]["value"]["err"] = {
            "InstructionError": [0, {"Custom": 6001}]
        }
        failed = _parse_transport_response(200, json.dumps(payload))
        self.assertEqual(failed["simulation_status"], "failed")
        self.assertIn("InstructionError", failed["simulation_error"])
        self.assertEqual(failed["units_consumed"], 1_714)

        rpc_error = _parse_transport_response(
            200,
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "error": {"code": -32000, "message": "rate limited"},
                }
            ),
        )
        self.assertEqual(rpc_error["simulation_status"], "rpc_error")
        self.assertIn("rate limited", rpc_error["simulation_error"])
        self.assertEqual(rpc_error["rpc_error"]["code"], -32000)

    def test_http_and_invalid_payloads(self) -> None:
        http = _parse_transport_response(502, "upstream unavailable")
        self.assertEqual(http["simulation_status"], "rpc_http_error")
        self.assertEqual(http["simulation_error"], "HTTP 502")
        invalid = _parse_transport_response(200, "not json")
        self.assertEqual(invalid["simulation_status"], "invalid_response")
        missing = _parse_transport_response(200, json.dumps({"jsonrpc": "2.0"}))
        self.assertEqual(missing["simulation_status"], "invalid_response")


class ShyftObserverTests(unittest.IsolatedAsyncioTestCase):
    async def test_success_request_schema_observation_and_latency_scope(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            captured: dict[str, object] = {}

            def handler(request: httpx.Request) -> httpx.Response:
                captured["url"] = str(request.url)
                captured["body"] = json.loads(request.content)
                return httpx.Response(200, json=_success_payload())

            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            ticks = iter([1_000, 2_000])
            observer = ShyftSimulationObserver(
                _make_config(tmp), client=client, clock=lambda: next(ticks)
            )
            request = _make_request(
                metadata={"candidate_id": "cand-9", "entry_path": "jupiter"}
            )
            try:
                row = await observer.observe(request, observation_id="obs-1")
            finally:
                await observer.close()
                await client.aclose()

            body = captured["body"]
            self.assertEqual(body["jsonrpc"], "2.0")
            self.assertEqual(body["method"], "simulateTransaction")
            self.assertEqual(
                body["params"],
                [
                    TX_B64,
                    {
                        "encoding": "base64",
                        "commitment": "confirmed",
                        "replaceRecentBlockhash": True,
                        "sigVerify": False,
                        "innerInstructions": True,
                    },
                ],
            )
            self.assertNotIn("lamports", captured["body"])
            self.assertEqual(
                captured["url"], f"https://rpc.shyft.to?api_key={SECRET}"
            )

            self.assertEqual(row["schema"], SCHEMA)
            self.assertEqual(row["observation_id"], "obs-1")
            self.assertEqual(row["mint"], MINT)
            self.assertEqual(row["side"], "buy")
            self.assertEqual(row["transaction_source"], "jupiter_order_execute")
            self.assertEqual(row["transaction_bytes"], len(TX_BYTES))
            self.assertEqual(row["simulation_requested_ms"], 1_000)
            self.assertEqual(row["simulation_completed_ms"], 2_000)
            self.assertEqual(row["simulation_status"], "success")
            self.assertIsNone(row["simulation_error"])
            self.assertEqual(row["context_slot"], SLOT)
            self.assertEqual(row["units_consumed"], 1_714)
            self.assertEqual(len(row["simulation_logs"]), 2)
            self.assertEqual(len(row["pre_token_balances"]), 1)
            self.assertEqual(len(row["post_token_balances"]), 1)
            self.assertEqual(row["latency_scope"], LATENCY_SCOPE)
            self.assertGreaterEqual(row["response_latency_ms"], 0)
            self.assertNotIn("confirmation_ms", row)
            self.assertNotIn("fill_latency_ms", row)
            self.assertEqual(row["observer_endpoint"], DEFAULT_ENDPOINT)

            path = Path(tmp) / OUTPUT_FILENAME
            records = _read_records(path)
            self.assertEqual(records, [row])
            text = path.read_text(encoding="utf-8")
            self.assertNotIn(SECRET, text)

    async def test_failed_simulation_is_recorded_with_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            payload = _success_payload()
            payload["result"]["value"]["err"] = {"InstructionError": [1, "oops"]}

            def handler(request: httpx.Request) -> httpx.Response:
                return httpx.Response(200, json=payload)

            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            observer = ShyftSimulationObserver(_make_config(tmp), client=client)
            try:
                row = await observer.observe(_make_request())
            finally:
                await observer.close()
                await client.aclose()
            self.assertEqual(row["simulation_status"], "failed")
            self.assertIn("InstructionError", row["simulation_error"])
            self.assertEqual(row["units_consumed"], 1_714)

    async def test_timeout_and_network_errors_are_separate_statuses(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for index, (exc_factory, expected) in enumerate(
                [
                    (
                        lambda request: httpx.ReadTimeout(
                            "timed out", request=request
                        ),
                        "timeout",
                    ),
                    (
                        lambda request: httpx.ConnectError(
                            f"cannot reach {request.url}", request=request
                        ),
                        "rpc_network_error",
                    ),
                ]
            ):
                def handler(
                    request: httpx.Request, factory=exc_factory
                ) -> httpx.Response:
                    raise factory(request)

                client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
                observer = ShyftSimulationObserver(
                    _make_config(tmp), client=client
                )
                try:
                    row = await observer.observe(_make_request())
                finally:
                    await observer.close()
                    await client.aclose()
                self.assertEqual(row["simulation_status"], expected)
                self.assertIsNotNone(row["simulation_error"])
                self.assertTrue((Path(tmp) / OUTPUT_FILENAME).exists())
                text = (Path(tmp) / OUTPUT_FILENAME).read_text(encoding="utf-8")
                self.assertNotIn(SECRET, text)
                # Clear the file between loop iterations so both rows are fresh.
                (Path(tmp) / OUTPUT_FILENAME).unlink()

    async def test_secret_redaction_in_metadata_and_network_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            secret = "super-secret-key-987"

            def handler(request: httpx.Request) -> httpx.Response:
                raise httpx.ConnectError(
                    f"connect failed to {request.url}", request=request
                )

            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            config = _make_config(tmp, api_key=secret)
            observer = ShyftSimulationObserver(config, client=client)
            request = _make_request(
                metadata={
                    "api_key": secret,
                    "note": f"https://rpc.shyft.to?api_key={secret}",
                }
            )
            try:
                row = await observer.observe(request)
            finally:
                await observer.close()
                await client.aclose()
            dumped = json.dumps(row)
            self.assertNotIn(secret, dumped)
            self.assertIn("[REDACTED]", dumped)
            self.assertEqual(row["metadata"]["api_key"], "[REDACTED]")
            self.assertEqual(row["simulation_status"], "rpc_network_error")
            self.assertEqual(row["observer_endpoint"], DEFAULT_ENDPOINT)
            file_text = (Path(tmp) / OUTPUT_FILENAME).read_text(encoding="utf-8")
            self.assertNotIn(secret, file_text)
            self.assertNotIn("api_key=super", file_text)

    async def test_disabled_observer_does_not_call_network_or_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            def handler(request: httpx.Request) -> httpx.Response:
                raise AssertionError("network must not be called")

            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            observer = ShyftSimulationObserver(
                _make_config(tmp, enabled=False), client=client
            )
            with self.assertRaises(RuntimeError):
                await observer.observe(_make_request())
            result = await observer.enqueue(_make_request())
            self.assertIsNone(result)
            self.assertEqual(observer.health()["skipped_disabled"], 1)
            await observer.close()
            await client.aclose()
            self.assertFalse((Path(tmp) / OUTPUT_FILENAME).exists())

    async def test_enqueue_does_not_wait_for_simulation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            started = asyncio.Event()
            release = asyncio.Event()

            async def handler(request: httpx.Request) -> httpx.Response:
                started.set()
                await release.wait()
                return httpx.Response(200, json=_success_payload())

            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            observer = ShyftSimulationObserver(_make_config(tmp), client=client)
            begin = time.monotonic()
            obs_id = await observer.enqueue(
                _make_request(), observation_id="async-1"
            )
            elapsed = time.monotonic() - begin
            self.assertEqual(obs_id, "async-1")
            self.assertLess(elapsed, 0.25)
            await asyncio.wait_for(started.wait(), timeout=1.0)
            self.assertEqual(_read_records(Path(tmp) / OUTPUT_FILENAME), [])
            release.set()
            await observer.close(timeout_s=2.0)
            await client.aclose()
            records = _read_records(Path(tmp) / OUTPUT_FILENAME)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["observation_id"], "async-1")
            self.assertEqual(records[0]["simulation_status"], "success")

    async def test_queue_overflow_is_recorded_without_blocking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            started = asyncio.Event()
            release = asyncio.Event()

            async def handler(request: httpx.Request) -> httpx.Response:
                started.set()
                await release.wait()
                return httpx.Response(200, json=_success_payload())

            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            observer = ShyftSimulationObserver(
                _make_config(tmp, max_concurrency=1, queue_max=1),
                client=client,
            )
            self.assertEqual(
                await observer.enqueue(_make_request(), observation_id="q-1"),
                "q-1",
            )
            await asyncio.wait_for(started.wait(), timeout=1.0)
            self.assertEqual(
                await observer.enqueue(_make_request(), observation_id="q-2"),
                "q-2",
            )
            third = await observer.enqueue(
                _make_request(), observation_id="q-3"
            )
            self.assertIsNone(third)
            self.assertEqual(observer.health()["dropped_queue_full"], 1)
            release.set()
            await observer.close(timeout_s=2.0)
            await client.aclose()

            records = _read_records(Path(tmp) / OUTPUT_FILENAME)
            by_id = {record["observation_id"]: record for record in records}
            self.assertEqual(by_id["q-1"]["simulation_status"], "success")
            self.assertEqual(by_id["q-2"]["simulation_status"], "success")
            dropped = by_id["q-3"]
            self.assertEqual(dropped["simulation_status"], "not_run_queue_full")
            self.assertIsNone(dropped["simulation_requested_ms"])
            self.assertIsNotNone(dropped["simulation_completed_ms"])
            self.assertIsNone(dropped["response_latency_ms"])
            self.assertIsNone(dropped["units_consumed"])
            self.assertEqual(dropped["simulation_logs"], [])

    async def test_shutdown_marks_queued_work_not_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            started = asyncio.Event()
            release = asyncio.Event()

            async def handler(request: httpx.Request) -> httpx.Response:
                started.set()
                await release.wait()
                return httpx.Response(200, json=_success_payload())

            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            observer = ShyftSimulationObserver(
                _make_config(tmp, max_concurrency=1, queue_max=4),
                client=client,
            )
            await observer.enqueue(_make_request(), observation_id="s-1")
            await asyncio.wait_for(started.wait(), timeout=1.0)
            await observer.enqueue(_make_request(), observation_id="s-2")
            await observer.close(timeout_s=0.01)
            # Release the cancelled/in-flight handler after close.
            release.set()
            await asyncio.sleep(0)
            await client.aclose()
            records = _read_records(Path(tmp) / OUTPUT_FILENAME)
            by_id = {record["observation_id"]: record for record in records}
            self.assertEqual(
                by_id["s-2"]["simulation_status"], "not_run_shutdown"
            )
            self.assertEqual(observer.health()["dropped_shutdown"], 1)

    async def test_shutdown_interrupts_active_worker_and_records_terminal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            started = asyncio.Event()
            release = asyncio.Event()

            async def handler(request: httpx.Request) -> httpx.Response:
                started.set()
                await release.wait()
                return httpx.Response(200, json=_success_payload())

            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            observer = ShyftSimulationObserver(
                _make_config(tmp, max_concurrency=1, queue_max=4),
                client=client,
            )
            try:
                await observer.enqueue(_make_request(), observation_id="active-1")
                await asyncio.wait_for(started.wait(), timeout=1.0)
                await observer.enqueue(_make_request(), observation_id="queued-1")
                self.assertEqual(
                    observer.lifecycle_state, ObserverLifecycleState.OPEN
                )
                await observer.close(timeout_s=0.01)
                self.assertEqual(
                    observer.lifecycle_state, ObserverLifecycleState.CLOSED
                )
                self.assertIsNone(observer._io_executor)
                # Releasing a late handler must not append a second record.
                release.set()
                await asyncio.sleep(0.02)
                records = _read_records(Path(tmp) / OUTPUT_FILENAME)
                by_id = {
                    record["observation_id"]: record for record in records
                }
                self.assertEqual(set(by_id), {"active-1", "queued-1"})
                active = by_id["active-1"]
                self.assertEqual(
                    active["simulation_status"], "interrupted_shutdown"
                )
                self.assertIsNotNone(active["simulation_requested_ms"])
                self.assertIsNotNone(active["simulation_completed_ms"])
                self.assertIsNone(active["response_latency_ms"])
                queued = by_id["queued-1"]
                self.assertEqual(
                    queued["simulation_status"], "not_run_shutdown"
                )
                self.assertIsNone(queued["simulation_requested_ms"])
                self.assertIsNotNone(queued["simulation_completed_ms"])
                health = observer.health()
                self.assertEqual(health["interrupted_shutdown"], 1)
                self.assertEqual(health["dropped_shutdown"], 1)
                self.assertEqual(health["drain_timeout"], 1)
                await observer.close(timeout_s=0.1)
                self.assertIsNone(observer._io_executor)
            finally:
                release.set()
                await observer.close(timeout_s=0.1)
                await client.aclose()

    async def test_close_interrupts_active_direct_observe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            started = asyncio.Event()
            release = asyncio.Event()

            async def handler(request: httpx.Request) -> httpx.Response:
                started.set()
                await release.wait()
                return httpx.Response(200, json=_success_payload())

            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            observer = ShyftSimulationObserver(_make_config(tmp), client=client)
            observe_task: asyncio.Task[dict[str, object]] | None = None
            try:
                observe_task = asyncio.create_task(
                    observer.observe(
                        _make_request(), observation_id="direct-active"
                    )
                )
                await asyncio.wait_for(started.wait(), timeout=1.0)
                await observer.close(timeout_s=0.01)
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(observe_task, timeout=1.0)
                release.set()
                await asyncio.sleep(0.02)
                records = _read_records(Path(tmp) / OUTPUT_FILENAME)
                self.assertEqual(len(records), 1)
                self.assertEqual(
                    records[0]["observation_id"], "direct-active"
                )
                self.assertEqual(
                    records[0]["simulation_status"],
                    "interrupted_shutdown",
                )
                self.assertEqual(
                    observer.health()["interrupted_shutdown"], 1
                )
                self.assertIsNone(observer._io_executor)
                self.assertEqual(
                    observer.lifecycle_state, ObserverLifecycleState.CLOSED
                )
            finally:
                release.set()
                if observe_task is not None and not observe_task.done():
                    observe_task.cancel()
                    await asyncio.gather(observe_task, return_exceptions=True)
                await observer.close(timeout_s=0.1)
                await client.aclose()

    async def test_direct_observe_racing_close_cannot_recreate_writer(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            calls = 0

            def handler(request: httpx.Request) -> httpx.Response:
                nonlocal calls
                calls += 1
                return httpx.Response(200, json=_success_payload())

            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            observer = ShyftSimulationObserver(_make_config(tmp), client=client)
            original_recovery = observer._ensure_recovered_async
            recovery_done = asyncio.Event()
            release_observe = asyncio.Event()

            async def delayed_recovery() -> None:
                await original_recovery()
                recovery_done.set()
                await release_observe.wait()

            observer._ensure_recovered_async = delayed_recovery  # type: ignore[method-assign]
            observe_task: asyncio.Task[dict[str, object]] | None = None
            try:
                observe_task = asyncio.create_task(
                    observer.observe(
                        _make_request(), observation_id="race-observe"
                    )
                )
                await asyncio.wait_for(recovery_done.wait(), timeout=1.0)
                await observer.close(timeout_s=0.1)
                self.assertEqual(
                    observer.lifecycle_state, ObserverLifecycleState.CLOSED
                )
                self.assertIsNone(observer._io_executor)
                release_observe.set()
                with self.assertRaises(RuntimeError):
                    await asyncio.wait_for(observe_task, timeout=1.0)
                self.assertIsNone(observer._io_executor)
                self.assertEqual(
                    observer.lifecycle_state, ObserverLifecycleState.CLOSED
                )
                self.assertEqual(calls, 0)
                self.assertFalse(
                    (Path(tmp) / OUTPUT_FILENAME).exists()
                )
            finally:
                release_observe.set()
                if observe_task is not None and not observe_task.done():
                    observe_task.cancel()
                    await asyncio.gather(observe_task, return_exceptions=True)
                await observer.close(timeout_s=0.1)
                await client.aclose()

    async def test_duplicate_observation_id_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            calls = 0

            def handler(request: httpx.Request) -> httpx.Response:
                nonlocal calls
                calls += 1
                return httpx.Response(200, json=_success_payload())

            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            observer = ShyftSimulationObserver(_make_config(tmp), client=client)
            try:
                first = await observer.observe(
                    _make_request(), observation_id="same-1"
                )
                second = await observer.observe(
                    _make_request(), observation_id="same-1"
                )
            finally:
                await observer.close()
                await client.aclose()
            self.assertEqual(calls, 1)
            self.assertEqual(first, second)
            self.assertEqual(observer.health()["skipped_duplicate"], 1)
            self.assertEqual(
                len(_read_records(Path(tmp) / OUTPUT_FILENAME)), 1
            )

    async def test_enqueue_deduplicates_same_observation_id(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            calls = 0

            def handler(request: httpx.Request) -> httpx.Response:
                nonlocal calls
                calls += 1
                return httpx.Response(200, json=_success_payload())

            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            observer = ShyftSimulationObserver(_make_config(tmp), client=client)
            first = await observer.enqueue(
                _make_request(), observation_id="dup-enqueue"
            )
            second = await observer.enqueue(
                _make_request(), observation_id="dup-enqueue"
            )
            await observer.close(timeout_s=2.0)
            await client.aclose()
            self.assertIsNotNone(first)
            self.assertIsNone(second)
            self.assertEqual(observer.health()["dropped_duplicate"], 1)
            self.assertEqual(calls, 1)
            self.assertEqual(
                len(_read_records(Path(tmp) / OUTPUT_FILENAME)), 1
            )

    async def test_recovery_ignores_bad_lines_and_preserves_append(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / OUTPUT_FILENAME
            existing = {
                "schema": SCHEMA,
                "observation_id": "dup-1",
                "mint": "OldMint",
                "simulation_status": "success",
            }
            path.write_text(
                json.dumps(existing) + "\n{broken json\n\n", encoding="utf-8"
            )
            calls = 0

            def handler(request: httpx.Request) -> httpx.Response:
                nonlocal calls
                calls += 1
                return httpx.Response(200, json=_success_payload())

            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            observer = ShyftSimulationObserver(_make_config(tmp), client=client)
            try:
                duplicate = await observer.observe(
                    _make_request(), observation_id="dup-1"
                )
                enqueued_duplicate = await observer.enqueue(
                    _make_request(), observation_id="dup-1"
                )
                fresh = await observer.observe(
                    _make_request(), observation_id="new-1"
                )
            finally:
                await observer.close()
                await client.aclose()
            self.assertEqual(duplicate["mint"], "OldMint")
            self.assertIsNone(enqueued_duplicate)
            self.assertEqual(fresh["observation_id"], "new-1")
            self.assertEqual(calls, 1)
            self.assertGreaterEqual(
                observer.health()["recovery_bad_lines"], 1
            )
            self.assertEqual(observer.health()["recovered_records"], 1)
            lines = path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(lines[0], json.dumps(existing))
            self.assertEqual(lines[1], "{broken json")
            self.assertEqual(json.loads(lines[-1])["observation_id"], "new-1")

    async def test_write_failure_is_non_fatal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            unwritable = Path(tmp) / "file-parent"
            unwritable.write_text("not a directory", encoding="utf-8")

            def handler(request: httpx.Request) -> httpx.Response:
                return httpx.Response(200, json=_success_payload())

            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            config = _make_config(
                tmp, output_path=unwritable / "execution_simulation.jsonl"
            )
            observer = ShyftSimulationObserver(config, client=client)
            try:
                row = await observer.observe(_make_request())
            finally:
                await observer.close()
                await client.aclose()
            self.assertEqual(observer.health()["write_errors"], 1)
            self.assertEqual(observer.health()["unpersisted"], 1)
            self.assertEqual(row["simulation_status"], "success")


    async def test_slow_recovery_does_not_block_enqueue_or_event_loop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / OUTPUT_FILENAME
            existing = {
                "schema": SCHEMA,
                "observation_id": "disk-1",
                "mint": "OldMint",
                "simulation_status": "success",
            }
            path.write_text(json.dumps(existing) + "\n", encoding="utf-8")
            entered = threading.Event()
            release = threading.Event()
            original_recovery = ShyftSimulationObserver._load_existing_records

            def slow_recovery(self: ShyftSimulationObserver) -> None:
                entered.set()
                release.wait(timeout=3.0)
                return original_recovery(self)

            calls = 0

            def handler(request: httpx.Request) -> httpx.Response:
                nonlocal calls
                calls += 1
                return httpx.Response(200, json=_success_payload())

            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            observer = ShyftSimulationObserver(_make_config(tmp), client=client)
            ticks = 0
            stop = asyncio.Event()

            async def heartbeat() -> None:
                nonlocal ticks
                while not stop.is_set():
                    ticks += 1
                    await asyncio.sleep(0.01)

            heartbeat_task: asyncio.Task[None] | None = None
            try:
                with patch.object(
                    ShyftSimulationObserver,
                    "_load_existing_records",
                    slow_recovery,
                ):
                    observe_task = asyncio.create_task(
                        observer.observe(
                            _make_request(), observation_id="obs-direct"
                        )
                    )
                    while not entered.is_set():
                        await asyncio.sleep(0.005)
                    heartbeat_task = asyncio.create_task(heartbeat())
                    begin = time.monotonic()
                    enqueued = await observer.enqueue(
                        _make_request(), observation_id="obs-enqueue"
                    )
                    enqueue_elapsed = time.monotonic() - begin
                    self.assertEqual(enqueued, "obs-enqueue")
                    self.assertLess(enqueue_elapsed, 0.2)
                    # Queue a duplicate of an on-disk record while recovery is
                    # still blocked; it is reconciled once recovery finishes.
                    duplicate = await observer.enqueue(
                        _make_request(), observation_id="disk-1"
                    )
                    self.assertIsNotNone(duplicate)
                    await asyncio.sleep(0.12)
                    self.assertGreaterEqual(ticks, 3)
                    self.assertFalse(observe_task.done())

                    release.set()
                    row = await asyncio.wait_for(observe_task, timeout=2.0)
                    self.assertEqual(row["observation_id"], "obs-direct")
                    await observer.close(timeout_s=3.0)

                records = _read_records(path)
                self.assertEqual(
                    sorted(record["observation_id"] for record in records),
                    ["disk-1", "obs-direct", "obs-enqueue"],
                )
                self.assertEqual(calls, 2)
                self.assertEqual(observer.health()["recovered_records"], 1)
                self.assertGreaterEqual(
                    observer.health()["skipped_duplicate"], 1
                )
            finally:
                release.set()
                stop.set()
                if heartbeat_task is not None:
                    await heartbeat_task
                await observer.close(timeout_s=1.0)
                await client.aclose()

    async def test_slow_fsync_does_not_block_observe_event_loop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            def handler(request: httpx.Request) -> httpx.Response:
                return httpx.Response(200, json=_success_payload())

            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            observer = ShyftSimulationObserver(_make_config(tmp), client=client)
            original_fsync = os.fsync
            fsync_started = threading.Event()

            def slow_fsync(fd: int) -> None:
                fsync_started.set()
                time.sleep(0.3)
                original_fsync(fd)

            ticks = 0
            stop = asyncio.Event()

            async def heartbeat() -> None:
                nonlocal ticks
                while not stop.is_set():
                    ticks += 1
                    await asyncio.sleep(0.01)

            heartbeat_task: asyncio.Task[None] | None = None
            try:
                with patch.object(shyft_simulation.os, "fsync", slow_fsync):
                    observe_task = asyncio.create_task(
                        observer.observe(
                            _make_request(), observation_id="obs-slow-fsync"
                        )
                    )
                    wait_deadline = time.monotonic() + 2.0
                    while not fsync_started.is_set():
                        self.assertLess(time.monotonic(), wait_deadline)
                        await asyncio.sleep(0.005)
                    heartbeat_task = asyncio.create_task(heartbeat())
                    await asyncio.sleep(0.12)
                    self.assertGreaterEqual(ticks, 3)
                    self.assertFalse(observe_task.done())
                    row = await asyncio.wait_for(observe_task, timeout=2.0)
                    self.assertEqual(row["observation_id"], "obs-slow-fsync")
                    await observer.close(timeout_s=2.0)
                records = _read_records(Path(tmp) / OUTPUT_FILENAME)
                self.assertEqual(len(records), 1)
                self.assertEqual(
                    records[0]["observation_id"], "obs-slow-fsync"
                )
            finally:
                stop.set()
                if heartbeat_task is not None:
                    await heartbeat_task
                await observer.close(timeout_s=1.0)
                await client.aclose()

    async def test_slow_fsync_keeps_overflow_enqueue_and_event_loop_responsive(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            started = asyncio.Event()
            release_http = asyncio.Event()

            async def handler(request: httpx.Request) -> httpx.Response:
                if not started.is_set():
                    started.set()
                    await release_http.wait()
                return httpx.Response(200, json=_success_payload())

            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            observer = ShyftSimulationObserver(
                _make_config(tmp, max_concurrency=1, queue_max=1),
                client=client,
            )
            original_fsync = os.fsync
            fsync_started = threading.Event()

            def slow_fsync(fd: int) -> None:
                fsync_started.set()
                time.sleep(0.3)
                original_fsync(fd)

            ticks = 0
            stop = asyncio.Event()

            async def heartbeat() -> None:
                nonlocal ticks
                while not stop.is_set():
                    ticks += 1
                    await asyncio.sleep(0.01)

            heartbeat_task: asyncio.Task[None] | None = None
            try:
                with patch.object(shyft_simulation.os, "fsync", slow_fsync):
                    self.assertEqual(
                        await observer.enqueue(
                            _make_request(), observation_id="q-1"
                        ),
                        "q-1",
                    )
                    await asyncio.wait_for(started.wait(), timeout=1.0)
                    self.assertEqual(
                        await observer.enqueue(
                            _make_request(), observation_id="q-2"
                        ),
                        "q-2",
                    )
                    begin = time.monotonic()
                    overflow = await observer.enqueue(
                        _make_request(), observation_id="q-3"
                    )
                    overflow_elapsed = time.monotonic() - begin
                    self.assertIsNone(overflow)
                    # A synchronous overflow write + slow fsync would block for
                    # at least 0.3 s here.
                    self.assertLess(overflow_elapsed, 0.2)
                    # Wait until the writer thread is actually inside fsync so
                    # the heartbeat and second overflow run during blocked I/O.
                    wait_deadline = time.monotonic() + 2.0
                    while not fsync_started.is_set():
                        self.assertLess(time.monotonic(), wait_deadline)
                        await asyncio.sleep(0.005)
                    heartbeat_task = asyncio.create_task(heartbeat())
                    begin = time.monotonic()
                    overflow_again = await observer.enqueue(
                        _make_request(), observation_id="q-4"
                    )
                    again_elapsed = time.monotonic() - begin
                    self.assertIsNone(overflow_again)
                    self.assertLess(again_elapsed, 0.2)
                    await asyncio.sleep(0.12)
                    self.assertGreaterEqual(ticks, 3)
                    self.assertEqual(
                        observer.health()["dropped_queue_full"], 2
                    )
                    release_http.set()
                    await observer.close(timeout_s=4.0)

                records = _read_records(Path(tmp) / OUTPUT_FILENAME)
                by_id = {
                    record["observation_id"]: record for record in records
                }
                self.assertEqual(
                    set(by_id), {"q-1", "q-2", "q-3", "q-4"}
                )
                self.assertEqual(by_id["q-1"]["simulation_status"], "success")
                self.assertEqual(by_id["q-2"]["simulation_status"], "success")
                for queued_full in ("q-3", "q-4"):
                    self.assertEqual(
                        by_id[queued_full]["simulation_status"],
                        "not_run_queue_full",
                    )
            finally:
                release_http.set()
                stop.set()
                if heartbeat_task is not None:
                    await heartbeat_task
                await observer.close(timeout_s=2.0)
                await client.aclose()


class ShyftIsolationTests(unittest.TestCase):
    def test_module_never_sends_or_imports_signing_code(self) -> None:
        source = Path(shyft_simulation.__file__).read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        self.assertNotIn("solders", imported)
        self.assertNotIn("wallet", imported)
        self.assertNotIn("execution", imported)
        self.assertNotIn("stream_migrate_lane", imported)
        rpc_methods = {
            node.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and node.value
            in {
                "simulateTransaction",
                "simulateBundle",
                "sendTransaction",
                "sendRawTransaction",
                "sendBundle",
            }
        }
        self.assertEqual(rpc_methods, {"simulateTransaction"})
        self.assertNotIn("SOLANA_PRIVATE_KEY", source)

    def test_cli_builds_request_from_env_file_and_masks_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(
                f"SHYFT_RPC_URL={DEFAULT_ENDPOINT}\nSHYFT_API_KEY={SECRET}\n",
                encoding="utf-8",
            )
            output = Path(tmp) / OUTPUT_FILENAME
            captured: dict[str, object] = {}

            async def fake_observe(
                self: ShyftSimulationObserver,
                request: SimulationRequest,
                **kwargs: object,
            ) -> dict[str, object]:
                captured["request"] = request
                captured["config"] = self.config
                return {"simulation_status": "success", "mint": request.mint}

            stdout = io.StringIO()
            with (
                patch.dict(os.environ, _clean_env(), clear=True),
                patch.object(
                    ShyftSimulationObserver, "observe", new=fake_observe
                ),
                contextlib.redirect_stdout(stdout),
            ):
                code = shyft_simulation.main(
                    [
                        "--env-file",
                        str(env_file),
                        "--transaction-b64",
                        TX_B64,
                        "--mint",
                        MINT,
                        "--side",
                        "sell",
                        "--source",
                        "pumpapi_local_transaction",
                        "--output",
                        str(output),
                        "--metadata-json",
                        '{"tag":"cli"}',
                    ]
                )
            self.assertEqual(code, 0)
            self.assertNotIn(SECRET, stdout.getvalue())
            self.assertIn('"simulation_status":"success"', stdout.getvalue())
            request = captured["request"]
            config = captured["config"]
            self.assertIsInstance(request, SimulationRequest)
            self.assertIsInstance(config, ShyftSimulationConfig)
            self.assertEqual(request.side, "sell")
            self.assertEqual(
                request.transaction_source, "pumpapi_local_transaction"
            )
            self.assertEqual(request.metadata, {"tag": "cli"})
            self.assertTrue(config.enabled)
            self.assertEqual(config.output_path, output)
            self.assertEqual(config.api_key, SECRET)

    def test_cli_missing_key_fails_without_network(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text("", encoding="utf-8")
            output = io.StringIO()
            with (
                patch.dict(os.environ, _clean_env(), clear=True),
                contextlib.redirect_stdout(output),
            ):
                code = shyft_simulation.main(
                    [
                        "--env-file",
                        str(env_file),
                        "--transaction-b64",
                        TX_B64,
                        "--mint",
                        MINT,
                        "--side",
                        "buy",
                        "--source",
                        "local",
                        "--output",
                        str(Path(tmp) / OUTPUT_FILENAME),
                    ]
                )
            self.assertEqual(code, 2)
            self.assertIn("ValueError", output.getvalue())


if __name__ == "__main__":
    unittest.main()
