"""Measurement-only keyless Jupiter order probe for the paper lane.

The paper lane records feed-print marks; it never builds or signs a swap
transaction.  To observe what an unsigned Jupiter route would do without
touching the strategy, PnL or quote path, this probe fetches a Jupiter
``/order`` transaction using a public taker address (``SHYFT_SIMULATION_TAKER``
or the documented public canary address by default), then hands that unsigned
transaction to :class:`paper_bot.shyft_simulation.ShyftSimulationObserver`.

Safety boundaries:

* Measurement only.  Nothing here is read by entry, exit, quote-guard, sample
  or PnL logic; a failed fetch or Shyft call is logged/counted and never raises
  into the lane.
* No wallet secret is read, no transaction is signed, and nothing is sent to
  a broadcast endpoint.  The taker is a public address used only as Jupiter's
  ``taker`` query parameter so ``/order`` returns a transaction to simulate.
* Jupiter ``/order`` only builds a sell transaction when the taker can fund the
  token amount; a shared public taker does not hold arbitrary paper mints, so
  this probe schedules entry (buy) observations only.  A failed sell build is
  not recorded as a Shyft simulation.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import math
import os
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Mapping

import httpx

from .models import WSOL_MINT
from .shyft_simulation import SimulationRequest, ShyftSimulationObserver

LOGGER = logging.getLogger(__name__)

DEFAULT_JUPITER_BASE_URL = "https://api.jup.ag/swap/v2"
DEFAULT_TAKER = "8tyAik6H5Xa8EKxf6xm1Lf6wpDzFa8WjQkUjr6zQ1tuc"
TRANSACTION_SOURCE = "jupiter_order_execute"
_BASE58_PUBLIC_ADDRESS_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")


class _OrderProbeSkip(RuntimeError):
    """Expected best-effort skip (network/HTTP/provider), not a crash."""


def _get(
    env: Mapping[str, str] | None,
    name: str,
    default: str = "",
) -> str:
    source = env or {}
    return str(source.get(name) or os.environ.get(name) or default).strip()


@dataclass(frozen=True, slots=True)
class PaperShyftProbeConfig:
    """Settings for the keyless Jupiter entry transaction probe."""

    taker: str = DEFAULT_TAKER
    jupiter_base_url: str = DEFAULT_JUPITER_BASE_URL
    jupiter_api_key: str = field(default="", repr=False)
    timeout_s: float = 8.0
    max_pending: int = 64

    def __post_init__(self) -> None:
        taker = str(self.taker or "").strip()
        if not _BASE58_PUBLIC_ADDRESS_RE.fullmatch(taker):
            raise ValueError(
                "SHYFT_SIMULATION_TAKER must be a base58 Solana public address"
            )
        base_url = str(self.jupiter_base_url or "").strip().rstrip("/")
        if not base_url:
            raise ValueError("Jupiter base URL must not be empty")
        if not math.isfinite(self.timeout_s) or self.timeout_s <= 0:
            raise ValueError("probe timeout_s must be positive and finite")
        if self.max_pending < 1:
            raise ValueError("probe max_pending must be >= 1")
        object.__setattr__(self, "taker", taker)
        object.__setattr__(self, "jupiter_base_url", base_url)
        object.__setattr__(
            self, "jupiter_api_key", str(self.jupiter_api_key or "").strip()
        )

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        default_timeout_s: float | None = None,
    ) -> PaperShyftProbeConfig:
        configured = _get(env, "SHYFT_SIMULATION_PROBE_TIMEOUT_S")
        if configured:
            try:
                resolved_timeout = float(configured)
            except ValueError as exc:
                raise ValueError(
                    "SHYFT_SIMULATION_PROBE_TIMEOUT_S must be a number"
                ) from exc
        elif default_timeout_s is not None:
            resolved_timeout = float(default_timeout_s)
        else:
            resolved_timeout = 8.0
        return cls(
            taker=_get(env, "SHYFT_SIMULATION_TAKER", DEFAULT_TAKER),
            jupiter_base_url=DEFAULT_JUPITER_BASE_URL,
            jupiter_api_key=_get(env, "JUPITER_API_KEY"),
            timeout_s=resolved_timeout,
        )


class PaperShyftProbe:
    """Fetch one unsigned buy transaction and enqueue it to Shyft.

    ``schedule_entry`` is synchronous and only creates a bounded background
    task, so it can be called from the lane's ``_open`` path without awaiting.
    The task uses its own HTTP client; a failure increments a counter and
    never propagates to the lane.
    """

    def __init__(
        self,
        config: PaperShyftProbeConfig,
        observer: ShyftSimulationObserver,
        *,
        client: httpx.AsyncClient | None = None,
        clock: Any | None = None,
    ) -> None:
        self.config = config
        self.observer = observer
        self._client = client
        self._owns_client = client is None
        self._clock = clock or (lambda: int(time.time() * 1000))
        self._pending: set[asyncio.Task[None]] = set()
        self._health: Counter[str] = Counter()
        self._closed = False

    @property
    def enabled(self) -> bool:
        return bool(self.observer.config.enabled) and not self._closed

    def health(self) -> dict[str, int]:
        return dict(self._health)

    def _inc(self, key: str, amount: int = 1) -> None:
        self._health[key] += amount

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self.config.timeout_s)
        return self._client

    def schedule_entry(
        self,
        *,
        observation_id: str,
        mint: str,
        in_amount: int,
        slippage_bps: int,
        metadata: Mapping[str, Any] | None = None,
    ) -> bool:
        """Schedule keyless buy-order simulation; never blocks or raises."""
        if not self.enabled:
            self._inc("skipped_disabled")
            return False
        mint = str(mint or "").strip()
        try:
            amount = int(in_amount)
            slippage = int(slippage_bps)
        except (TypeError, ValueError):
            self._inc("invalid_request")
            return False
        if not mint or amount <= 0 or not 0 <= slippage <= 10_000:
            self._inc("invalid_request")
            return False
        observation_id = str(observation_id or "").strip()
        if not observation_id:
            self._inc("invalid_request")
            return False
        try:
            clean_metadata = dict(metadata or {})
        except (TypeError, ValueError):
            self._inc("invalid_request")
            return False
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._inc("schedule_no_loop")
            return False
        if len(self._pending) >= self.config.max_pending:
            self._inc("dropped_pending_full")
            return False
        coro = self._run_entry(
            observation_id=observation_id,
            mint=mint,
            amount=amount,
            slippage_bps=slippage,
            metadata=clean_metadata,
        )
        try:
            task = loop.create_task(
                coro, name=f"shyft-probe-{mint[:8]}"
            )
        except (RuntimeError, TypeError):
            coro.close()
            self._inc("schedule_no_loop")
            return False
        self._pending.add(task)
        self._inc("scheduled")
        task.add_done_callback(self._task_done)
        return True

    def _task_done(self, task: asyncio.Task[None]) -> None:
        self._pending.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            self._inc("probe_errors")
            LOGGER.warning(
                "Shyft simulation probe task failed: %s", type(exc).__name__
            )

    async def _fetch_order(
        self,
        *,
        mint: str,
        amount: int,
        slippage_bps: int,
    ) -> tuple[dict[str, Any], int, int, int]:
        """Return ``(payload, requested_ms, completed_ms, latency_ms)``."""
        params = {
            "inputMint": WSOL_MINT,
            "outputMint": mint,
            "amount": str(amount),
            "swapMode": "ExactIn",
            "slippageBps": str(slippage_bps),
            # Public address only: Jupiter builds an unsigned transaction for
            # a taker without any wallet key being read or used.
            "taker": self.config.taker,
        }
        headers = (
            {"x-api-key": self.config.jupiter_api_key}
            if self.config.jupiter_api_key
            else {}
        )
        requested_ms = int(self._clock())
        started = time.perf_counter()
        client = await self._get_client()
        try:
            response = await client.get(
                f"{self.config.jupiter_base_url}/order",
                params=params,
                headers=headers,
                timeout=self.config.timeout_s,
            )
        except httpx.TimeoutException as exc:
            self._inc("order_timeout")
            raise _OrderProbeSkip("order_timeout") from exc
        except httpx.HTTPError as exc:
            self._inc("order_network_error")
            raise _OrderProbeSkip("order_network_error") from exc
        completed_ms = int(self._clock())
        latency_ms = max(0, int((time.perf_counter() - started) * 1000))
        if response.status_code != 200:
            self._inc("order_http_error")
            LOGGER.warning(
                "Shyft probe Jupiter /order for %s returned HTTP %d",
                mint,
                response.status_code,
            )
            raise _OrderProbeSkip(f"order_http_{response.status_code}")
        try:
            payload = response.json()
        except ValueError as exc:
            self._inc("order_invalid_response")
            raise _OrderProbeSkip("order_invalid_json") from exc
        if not isinstance(payload, dict):
            self._inc("order_invalid_response")
            raise _OrderProbeSkip("order_invalid_payload")
        transaction = payload.get("transaction")
        if not isinstance(transaction, str) or not transaction.strip():
            self._inc("order_no_transaction")
            LOGGER.info(
                "Shyft probe Jupiter /order for %s returned no transaction "
                "(errorCode=%s)",
                mint,
                payload.get("errorCode"),
            )
            raise _OrderProbeSkip("order_no_transaction")
        transaction = transaction.strip()
        try:
            raw = base64.b64decode(transaction, validate=True)
        except Exception as exc:  # noqa: BLE001 - invalid provider payload
            self._inc("order_invalid_transaction")
            raise _OrderProbeSkip("order_invalid_transaction") from exc
        if not raw:
            self._inc("order_invalid_transaction")
            raise _OrderProbeSkip("order_empty_transaction")
        return payload, requested_ms, completed_ms, latency_ms

    async def _run_entry(
        self,
        *,
        observation_id: str,
        mint: str,
        amount: int,
        slippage_bps: int,
        metadata: dict[str, Any],
    ) -> None:
        try:
            payload, requested_ms, completed_ms, latency_ms = (
                await self._fetch_order(
                    mint=mint,
                    amount=amount,
                    slippage_bps=slippage_bps,
                )
            )
            self._inc("order_ok")
            enriched = dict(metadata)
            enriched.update(
                {
                    "probe": "stream_migrate_entry_keyless_jupiter_order",
                    "keyless_unsigned": True,
                    "taker": self.config.taker,
                    "jupiter_base_url": self.config.jupiter_base_url,
                    "jupiter_order_requested_ms": requested_ms,
                    "jupiter_order_completed_ms": completed_ms,
                    "jupiter_order_latency_ms": latency_ms,
                    "jupiter_order_slippage_bps": slippage_bps,
                    "jupiter_router": payload.get("router"),
                    "jupiter_request_id": payload.get("requestId"),
                    "jupiter_in_amount": payload.get("inAmount"),
                    "jupiter_out_amount": payload.get("outAmount"),
                    "jupiter_error_code": payload.get("errorCode"),
                    "jupiter_error_message": payload.get("errorMessage"),
                }
            )
            request = SimulationRequest(
                transaction_b64=str(payload["transaction"]).strip(),
                mint=mint,
                side="buy",
                transaction_source=TRANSACTION_SOURCE,
                metadata=enriched,
            )
            result = await self.observer.enqueue(
                request, observation_id=observation_id
            )
            if result is None:
                self._inc("enqueue_rejected")
            else:
                self._inc("enqueued")
        except asyncio.CancelledError:
            raise
        except _OrderProbeSkip as exc:
            LOGGER.info(
                "Shyft simulation probe skipped for %s: %s", mint, exc
            )
        except Exception as exc:  # noqa: BLE001 - measurement must not escape
            self._inc("probe_errors")
            LOGGER.warning(
                "Shyft simulation probe failed for %s: %s",
                mint,
                type(exc).__name__,
            )

    async def close(self) -> None:
        """Cancel pending fetches and close the owned HTTP client."""
        if self._closed:
            return
        self._closed = True
        pending = list(self._pending)
        if pending:
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        self._pending.clear()
        client = self._client if self._owns_client else None
        if client is not None:
            self._client = None
            try:
                await client.aclose()
            except Exception:  # noqa: BLE001 - close is best effort
                self._inc("close_errors")
                LOGGER.warning("Shyft probe HTTP client close failed")
