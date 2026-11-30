"""Stage A shadow capture for the entry-time exitability gate.

This module is measurement infrastructure, not a strategy change. Given the
candidate stream that reaches the normal entry decision, it obtains a buy quote
for the configured notional and then a sell quote for the *exact raw token
amount* returned by that buy quote, classifies the round trip with the frozen
gate rules, and appends an audit record.

Design constraints from the preregistration (Stage A):

* It never blocks, vetoes, or reorders a strategy decision. ``enqueue`` returns
  immediately after a bounded queue insert; quote work happens in a small,
  bounded worker pool.
* Every failure is recorded with its own status. A timeout is ``unavailable``,
  an explicit no-route is ``no_route``, and neither is ever a dust result.
* Records are append-only JSONL in an experiment-specific directory, separate
  from the strategy's trading-state database.
* ``started`` records make work durable before the quote is attempted; a
  restart marks unmatched ``started`` records ``incomplete`` instead of
  silently dropping them.
* No signing, transaction construction, or broadcasting is reachable here.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .entry_exitability import (
    DUST_RATIO_MAX,
    MAX_PAIR_ELAPSED_MS,
    STATUS_PASS,
    STATUS_REJECT_DUST,
    STATUS_REJECT_INVALID,
    STATUS_REJECT_NO_ROUTE,
    STATUS_REJECT_QUOTE_UNAVAILABLE,
    STATUS_REJECT_STALE,
    classify_quote_entry_exitability,
    min_output_amount_raw,
)
from .quotes import QuoteError

LOGGER = logging.getLogger(__name__)

EXPERIMENT_ID = "scanner_pumpfun_amm_entry_exitability_v1"
STAGE_A_ID = f"{EXPERIMENT_ID}_stage_a"
DATA_VERSION = 1
RECORDS_FILE = "stage_a.jsonl"

# Status labels stored per side, independent of the combined gate status.
SIDE_VALID = "valid"
SIDE_NO_ROUTE = "no_route"
SIDE_UNAVAILABLE = "unavailable"
SIDE_INVALID = "invalid"
SIDE_STALE = "stale"

# Keys that must never reach an audit file even if a provider echoes a request.
_SENSITIVE_KEY_PARTS = ("apikey", "api_key", "secret", "authorization", "signature")

_STATUS_LABELS = {
    STATUS_PASS: SIDE_VALID,
    STATUS_REJECT_DUST: SIDE_VALID,
    STATUS_REJECT_NO_ROUTE: SIDE_NO_ROUTE,
    STATUS_REJECT_QUOTE_UNAVAILABLE: SIDE_UNAVAILABLE,
    STATUS_REJECT_STALE: SIDE_STALE,
    STATUS_REJECT_INVALID: SIDE_INVALID,
}


def _side_status(gate_status: str) -> str:
    return _STATUS_LABELS.get(gate_status, SIDE_INVALID)


def _sanitize(payload: Any) -> Any:
    """Drop request credentials if a provider ever echoes one back."""
    if not isinstance(payload, dict):
        return payload
    cleaned: dict[str, Any] = {}
    for key, value in payload.items():
        lowered = str(key).lower()
        if any(part in lowered for part in _SENSITIVE_KEY_PARTS):
            continue
        cleaned[key] = value
    return cleaned


@dataclass(slots=True)
class ShadowCaptureConfig:
    """Bounded resources and frozen thresholds for Stage A."""

    directory: Path
    experiment_id: str = STAGE_A_ID
    dust_ratio_max: float = DUST_RATIO_MAX
    max_pair_elapsed_ms: int = MAX_PAIR_ELAPSED_MS
    max_concurrency: int = 2
    quote_timeout_ms: int = 8_000
    queue_max: int = 256
    drain_timeout_s: float = 5.0

    def __post_init__(self) -> None:
        if not 0 < self.dust_ratio_max <= 1.0:
            raise ValueError("dust_ratio_max must be in (0, 1]")
        if self.max_pair_elapsed_ms < 0:
            raise ValueError("max_pair_elapsed_ms must be non-negative")
        if self.max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1")
        if self.quote_timeout_ms <= 0:
            raise ValueError("quote_timeout_ms must be positive")
        if self.queue_max < 1:
            raise ValueError("queue_max must be >= 1")
        if self.drain_timeout_s < 0:
            raise ValueError("drain_timeout_s must be non-negative")


@dataclass(slots=True)
class ShadowJob:
    observation_id: str
    candidate_id: str
    rule: str
    mint: str
    signal_ts_ms: int
    decision_ts_ms: int
    attempt: int
    notional_sol: float
    reference_price_sol: float | None
    decimals: int | None
    liquidity_usd: float | None = None
    mcap_usd: float | None = None
    token_age_s: float | None = None


class ShadowCapture:
    """Append-only Stage A capture with a bounded async worker pool."""

    def __init__(
        self,
        config: ShadowCaptureConfig,
        quotes: Any,
        *,
        clock: Any | None = None,
    ) -> None:
        self.config = config
        self.quotes = quotes
        self._clock = clock or (lambda: int(time.time() * 1000))
        self._queue: asyncio.Queue[ShadowJob | None] = asyncio.Queue(
            maxsize=config.queue_max
        )
        self._workers: list[asyncio.Task[Any]] = []
        self._seen: set[str] = set()
        self._terminal: set[str] = set()
        self._started = False
        self._closing = False
        self._closed = False
        self._file: Any | None = None
        self._path = config.directory / RECORDS_FILE
        # Synchronous so a write cannot be interleaved by another task between
        # ``write`` and ``flush``; the event loop is single-threaded, but tests
        # and shutdown may call from different threads.
        self._write_lock = threading.Lock()
        self._health: Counter[str] = Counter()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    async def _ensure_started(self) -> None:
        if self._started:
            return
        self._started = True
        self.config.directory.mkdir(parents=True, exist_ok=True)
        self._file = open(self._path, "a", encoding="utf-8")  # noqa: SIM115
        self._recover()
        for index in range(self.config.max_concurrency):
            self._workers.append(
                asyncio.create_task(
                    self._worker(), name=f"exitability-shadow-{index}"
                )
            )

    def _recover(self) -> None:
        """Mark any ``started`` record without a terminal record incomplete."""
        if self._file is None:
            return
        self._file.flush()
        try:
            with open(self._path, encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        record = json.loads(line)
                    except ValueError:
                        self._health["recovery_bad_lines"] += 1
                        continue
                    observation_id = record.get("observation_id")
                    if not observation_id:
                        continue
                    self._seen.add(str(observation_id))
                    if record.get("record_type") in (
                        "observation",
                        "incomplete",
                        "dropped",
                    ):
                        self._terminal.add(str(observation_id))
        except FileNotFoundError:
            return
        except OSError:
            LOGGER.exception("could not read Stage A shadow records for recovery")
            return
        for observation_id in sorted(self._seen - self._terminal):
            self._append(
                {
                    "record_type": "incomplete",
                    "experiment_id": self.config.experiment_id,
                    "data_version": DATA_VERSION,
                    "observation_id": observation_id,
                    "reason": "restart_before_quote_completed",
                }
            )
            self._terminal.add(observation_id)
            self._health["recovered_incomplete"] += 1

    async def close(self, timeout_s: float | None = None) -> None:
        """Drain for a bounded time, mark leftovers incomplete, stop workers."""
        if self._closed:
            return
        self._closed = True
        self._closing = True
        await self._ensure_started()
        timeout = self.config.drain_timeout_s if timeout_s is None else timeout_s
        try:
            await asyncio.wait_for(self._queue.join(), timeout=timeout)
        except asyncio.TimeoutError:
            self._health["drain_timeout"] += 1
            while True:
                try:
                    job = self._queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                try:
                    if job is not None:
                        self._mark_incomplete(
                            job.observation_id, "shutdown_before_quote_completed"
                        )
                    self._health["incomplete_at_shutdown"] += 1
                finally:
                    self._queue.task_done()
        for worker in self._workers:
            worker.cancel()
        if self._workers:
            await asyncio.gather(*self._workers, return_exceptions=True)
        if self._file is not None:
            try:
                self._file.flush()
                self._file.close()
            finally:
                self._file = None
        LOGGER.info("Stage A shadow capture closed: %s", self.health())

    # ------------------------------------------------------------------
    # Producer API (called from the entry path; never blocks on quotes)
    # ------------------------------------------------------------------
    async def enqueue(
        self,
        *,
        rule: str,
        mint: str,
        signal_ts_ms: int,
        decision_ts_ms: int,
        attempt: int,
        notional_sol: float,
        reference_price_sol: float | None,
        decimals: int | None,
        liquidity_usd: float | None = None,
        mcap_usd: float | None = None,
        token_age_s: float | None = None,
    ) -> str | None:
        """Record a candidate and queue its quote pair. Returns the observation id.

        Returns ``None`` when the observation was deduplicated or dropped. The
        caller must ignore the result for trading purposes.
        """
        if self._closing:
            self._health["dropped_closing"] += 1
            return None
        await self._ensure_started()
        candidate_id = f"{rule}:{mint}:{signal_ts_ms}"
        observation_id = f"{candidate_id}:{attempt}"
        if observation_id in self._seen:
            self._health["dropped_duplicate"] += 1
            return None
        self._seen.add(observation_id)
        job = ShadowJob(
            observation_id=observation_id,
            candidate_id=candidate_id,
            rule=rule,
            mint=mint,
            signal_ts_ms=signal_ts_ms,
            decision_ts_ms=decision_ts_ms,
            attempt=attempt,
            notional_sol=notional_sol,
            reference_price_sol=reference_price_sol,
            decimals=decimals,
            liquidity_usd=liquidity_usd,
            mcap_usd=mcap_usd,
            token_age_s=token_age_s,
        )
        self._append(
            {
                "record_type": "started",
                "experiment_id": self.config.experiment_id,
                "data_version": DATA_VERSION,
                "observation_id": observation_id,
                "candidate_id": candidate_id,
                "rule": rule,
                "mint": mint,
                "signal_timestamp": signal_ts_ms,
                "decision_timestamp": decision_ts_ms,
                "attempt": attempt,
                "notional_sol": notional_sol,
                "liquidity_usd": liquidity_usd,
                "mcap_usd": mcap_usd,
                "token_age_s": token_age_s,
            },
            sync=False,
        )
        try:
            self._queue.put_nowait(job)
        except asyncio.QueueFull:
            self._health["dropped_queue_full"] += 1
            self._mark_incomplete(observation_id, "queue_full")
            return None
        self._health["enqueued"] += 1
        return observation_id

    async def record_outcome(
        self,
        observation_id: str,
        *,
        entered: bool,
        reason: str | None,
        ts_ms: int | None = None,
    ) -> None:
        """Record what the real lane did with the candidate. Best effort."""
        if self._closed:
            return
        await self._ensure_started()
        self._append(
            {
                "record_type": "outcome",
                "experiment_id": self.config.experiment_id,
                "data_version": DATA_VERSION,
                "observation_id": observation_id,
                "actual_entry_taken": bool(entered),
                "actual_entry_reason": reason,
                "outcome_timestamp": ts_ms if ts_ms is not None else self._clock(),
            }
        )

    # ------------------------------------------------------------------
    # Worker
    # ------------------------------------------------------------------
    async def _worker(self) -> None:
        while True:
            job = await self._queue.get()
            try:
                if job is None:
                    return
                await self._process(job)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - capture must never kill the bot
                self._health["worker_errors"] += 1
                LOGGER.exception(
                    "Stage A shadow worker failed for %s", job.observation_id
                )
                self._mark_incomplete(job.observation_id, "worker_error")
            finally:
                self._queue.task_done()

    async def _process(self, job: ShadowJob) -> None:
        started_monotonic = time.monotonic()
        timeout_s = self.config.quote_timeout_ms / 1000.0
        buy = None
        sell = None
        buy_reason: str | None = None
        sell_reason: str | None = None

        try:
            buy = await asyncio.wait_for(
                self.quotes.entry_quote(
                    job.mint,
                    job.notional_sol,
                    job.reference_price_sol,
                    decimals=job.decimals,
                ),
                timeout=timeout_s,
            )
        except asyncio.TimeoutError:
            self._health["buy_timeouts"] += 1
            buy_reason = "quote_timeout"
        except QuoteError as exc:
            buy_reason = exc.reason
        except Exception:  # noqa: BLE001
            self._health["buy_internal_errors"] += 1
            LOGGER.exception("Stage A buy quote failed for %s", job.mint)
            buy_reason = "shadow_internal_error"

        if buy is not None:
            sell_amount_raw = buy.out_amount
            try:
                sell = await asyncio.wait_for(
                    self._sell_quote(job, sell_amount_raw),
                    timeout=timeout_s,
                )
            except asyncio.TimeoutError:
                self._health["sell_timeouts"] += 1
                sell_reason = "quote_timeout"
            except QuoteError as exc:
                sell_reason = exc.reason
            except Exception:  # noqa: BLE001
                self._health["sell_internal_errors"] += 1
                LOGGER.exception("Stage A sell quote failed for %s", job.mint)
                sell_reason = "shadow_internal_error"

        buy_in_raw = buy.in_amount if buy is not None else None
        sell_out_raw = sell.out_amount if sell is not None else None
        sell_min_out_raw = (
            min_output_amount_raw(sell.raw) if sell is not None else None
        )

        if buy is not None and sell is not None:
            if buy.quoted_at_ms is not None and sell.quoted_at_ms is not None:
                pair_elapsed_ms = int(sell.quoted_at_ms - buy.quoted_at_ms)
            else:
                pair_elapsed_ms = int(
                    (time.monotonic() - started_monotonic) * 1000
                )
        else:
            pair_elapsed_ms = 0

        verdict = classify_quote_entry_exitability(
            buy_in_raw=buy_in_raw,
            sell_out_raw=sell_out_raw,
            sell_min_out_raw=sell_min_out_raw,
            dust_ratio_max=self.config.dust_ratio_max,
            pair_elapsed_ms=pair_elapsed_ms,
            max_pair_elapsed_ms=self.config.max_pair_elapsed_ms,
            buy_failed_reason=buy_reason,
            sell_failed_reason=sell_reason,
        )

        buy_status = SIDE_VALID if buy is not None else _side_status(verdict.status)
        if buy is None:
            # The sell side was never attempted; do not imply it was.
            sell_status = None
        else:
            sell_status = (
                SIDE_VALID if sell is not None else _side_status(verdict.status)
            )

        record = {
            "record_type": "observation",
            "experiment_id": self.config.experiment_id,
            "data_version": DATA_VERSION,
            "observation_id": job.observation_id,
            "candidate_id": job.candidate_id,
            "rule": job.rule,
            "mint": job.mint,
            "attempt": job.attempt,
            "signal_timestamp": job.signal_ts_ms,
            "decision_timestamp": job.decision_ts_ms,
            "buy_quote_timestamp": buy.quoted_at_ms if buy is not None else None,
            "sell_quote_timestamp": sell.quoted_at_ms if sell is not None else None,
            "buy_quote_latency_ms": buy.latency_ms if buy is not None else None,
            "sell_quote_latency_ms": sell.latency_ms if sell is not None else None,
            "pair_elapsed_ms": pair_elapsed_ms,
            "buy_input_amount": buy_in_raw,
            "buy_expected_output": buy.out_amount if buy is not None else None,
            "buy_output_decimals": job.decimals,
            "sell_input_amount": sell.in_amount if sell is not None else None,
            "sell_expected_output": sell_out_raw,
            "sell_min_output_amount": sell_min_out_raw,
            "quote_asset": "WSOL",
            "buy_route": buy.router if buy is not None else None,
            "sell_route": sell.router if sell is not None else None,
            "buy_status": buy_status,
            "sell_status": sell_status,
            "buy_error": buy_reason,
            "sell_error": sell_reason,
            "gate_classification": verdict.status,
            "exitability_ratio": verdict.ratio,
            "exitability_ratio_conservative": verdict.ratio_conservative,
            "would_reject": verdict.rejected,
            "actual_entry_taken": None,
            "actual_entry_reason": None,
            "liquidity_usd": job.liquidity_usd,
            "mcap_usd": job.mcap_usd,
            "token_age_s": job.token_age_s,
            "buy_price_impact_pct": buy.price_impact_pct if buy is not None else None,
            "sell_price_impact_pct": (
                sell.price_impact_pct if sell is not None else None
            ),
            "buy_slippage_bps": buy.slippage_bps if buy is not None else None,
            "sell_slippage_bps": sell.slippage_bps if sell is not None else None,
            "buy_raw": _sanitize(buy.raw) if buy is not None else None,
            "sell_raw": _sanitize(sell.raw) if sell is not None else None,
            "captured_at": self._clock(),
        }
        self._append(record)
        self._health["completed"] += 1
        if verdict.rejected:
            self._health[f"classified_{verdict.status.lower()}"] += 1

    async def _sell_quote(self, job: ShadowJob, amount_raw: int | None) -> Any:
        """Sell-quote the exact raw token amount from the buy quote."""
        if amount_raw is None or amount_raw <= 0:
            raise QuoteError(
                "quote_zero_amount", f"sell amount unavailable ({amount_raw})"
            )
        provider = getattr(self.quotes, "sell_quote_raw", None)
        if provider is not None:
            return await provider(
                job.mint,
                amount_raw,
                decimals=job.decimals,
                action="preflight",
            )
        # Compatibility for test/replay providers that only expose the float
        # path. The live provider always takes the exact raw amount above.
        decimals = job.decimals
        if decimals is None:
            raise QuoteError("unknown_decimals", "cannot convert raw amount")
        return await self.quotes.exit_quote(
            job.mint,
            amount_raw / (10**decimals),
            job.reference_price_sol,
            decimals=decimals,
            action="preflight",
        )

    # ------------------------------------------------------------------
    # Persistence / telemetry
    # ------------------------------------------------------------------
    def _mark_incomplete(self, observation_id: str, reason: str) -> None:
        if observation_id in self._terminal:
            return
        self._terminal.add(observation_id)
        self._append(
            {
                "record_type": "incomplete",
                "experiment_id": self.config.experiment_id,
                "data_version": DATA_VERSION,
                "observation_id": observation_id,
                "reason": reason,
                "captured_at": self._clock(),
            }
        )

    def _append(self, record: dict[str, Any], *, sync: bool = True) -> None:
        if self._file is None:
            return
        line = json.dumps(record, separators=(",", ":"), default=str)
        with self._write_lock:
            try:
                self._file.write(line + "\n")
                self._file.flush()
                if sync:
                    os.fsync(self._file.fileno())
            except OSError:
                self._health["write_errors"] += 1
                LOGGER.exception("could not write Stage A shadow record")

    def health(self) -> dict[str, Any]:
        snapshot = dict(self._health)
        snapshot.update(
            {
                "queue_size": self._queue.qsize(),
                "workers": len(self._workers),
                "started": self._started,
                "closing": self._closing,
                "records_path": str(self._path),
            }
        )
        return snapshot
