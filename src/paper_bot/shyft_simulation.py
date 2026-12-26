"""Read-only Shyft ``simulateTransaction`` observer for paper transactions.

This module is measurement infrastructure, not a strategy or execution change.
It takes an already-constructed transaction, asks Shyft to simulate it against
the current network context, and appends the result to its own
``execution_simulation.jsonl`` file. It never builds, signs, or broadcasts a
transaction and never reads a wallet or private key.

Safety and interpretation constraints:

* Disabled by default. Callers must explicitly enable it through
  :class:`ShyftSimulationConfig` / ``SHYFT_SIMULATION_ENABLED=1``.
* The observer is deliberately separate from the primary paper quote and PnL
  paths. Its output is never fed back into a trading decision.
* A Shyft simulation uses the network state available when the request is
  made. It is not a historical PumpAPI replay and does not reconstruct a past
  pool state.
* Response latency is only the Shyft RPC round-trip. It is not confirmation
  time, transaction landing time, or fill latency.
* A successful simulation (``err: null``) is not proof of on-chain execution.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import math
import os
import re
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

LOGGER = logging.getLogger(__name__)

DEFAULT_ENDPOINT = "https://rpc.shyft.to"
OUTPUT_FILENAME = "execution_simulation.jsonl"
SCHEMA = "shyft_simulation_observation_v1"
LATENCY_SCOPE = "shyft_rpc_response_only_not_confirmation_or_fill"

TRANSACTION_SOURCES = frozenset(
    {
        "jupiter_order_execute",
        "pumpapi_local_transaction",
        "local_signing_jito_rpcfast_beam",
        "local",
    }
)

_SENSITIVE_KEY_PARTS = (
    "apikey",
    "api_key",
    "secret",
    "authorization",
    "private_key",
    "password",
)
_API_KEY_QUERY_RE = re.compile(r"(?i)(api[_-]?key=)[^&\s\"']+")
_MAX_ERROR_CHARS = 2_000
_TRUE = frozenset({"1", "true", "yes", "on"})
_FALSE = frozenset({"0", "false", "no", "off"})


def _parse_bool(name: str, raw: str, default: bool) -> bool:
    value = raw.strip().lower()
    if not value:
        return default
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    raise ValueError(f"{name} must be a boolean (1/0, true/false, yes/no, on/off)")


def _parse_int(name: str, raw: str, default: int) -> int:
    value = raw.strip()
    if not value:
        return default
    try:
        return int(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc


def _parse_float(name: str, raw: str, default: float) -> float:
    value = raw.strip()
    if not value:
        return default
    try:
        parsed = float(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc
    if not math.isfinite(parsed):
        raise ValueError(f"{name} must be finite")
    return parsed


def _validated_endpoint(endpoint: str) -> str:
    value = str(endpoint or "").strip()
    if not value:
        raise ValueError("Shyft RPC endpoint must not be empty")
    parsed = urlsplit(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Shyft RPC endpoint must be an http(s) URL")
    return value


def _endpoint_api_key(endpoint: str) -> str:
    parsed = urlsplit(endpoint)
    for key, value in parse_qsl(parsed.query, keep_blank_values=True):
        if key.lower() in ("api_key", "apikey") and value:
            return value
    return ""


def _public_endpoint(endpoint: str) -> str:
    parsed = urlsplit(endpoint)
    query = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if key.lower() not in ("api_key", "apikey")
    ]
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query), ""))


def _request_endpoint(endpoint: str, api_key: str) -> str:
    parsed = urlsplit(endpoint)
    pairs = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if key.lower() not in ("api_key", "apikey")
    ]
    key = api_key.strip() or _endpoint_api_key(endpoint)
    if key:
        pairs.append(("api_key", key))
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(pairs), ""))


@dataclass(frozen=True, slots=True)
class ShyftSimulationConfig:
    """Runtime settings for the optional read-only simulation observer."""

    enabled: bool = False
    endpoint: str = DEFAULT_ENDPOINT
    api_key: str = ""
    output_path: Path = Path(OUTPUT_FILENAME)
    timeout_s: float = 10.0
    commitment: str = "confirmed"
    replace_recent_blockhash: bool = True
    sig_verify: bool = False
    inner_instructions: bool = True
    # Standard Solana ``simulateTransaction`` account config is a list of
    # addresses (not the boolean described by one Shyft doc paragraph). Empty
    # means omit the field entirely.
    accounts: tuple[str, ...] = ()
    min_context_slot: int | None = None
    max_concurrency: int = 1
    queue_max: int = 256
    drain_timeout_s: float = 5.0

    def __post_init__(self) -> None:
        normalized = _validated_endpoint(self.endpoint)
        object.__setattr__(self, "endpoint", normalized)
        object.__setattr__(self, "output_path", Path(self.output_path))
        object.__setattr__(self, "api_key", str(self.api_key or "").strip())
        if isinstance(self.accounts, str):
            accounts = tuple(
                part.strip() for part in self.accounts.split(",") if part.strip()
            )
        else:
            accounts = tuple(
                str(part).strip() for part in self.accounts if str(part).strip()
            )
        object.__setattr__(self, "accounts", accounts)
        if not math.isfinite(self.timeout_s) or self.timeout_s <= 0:
            raise ValueError("timeout_s must be a positive finite number")
        if self.commitment not in ("processed", "confirmed", "finalized"):
            raise ValueError("commitment must be processed, confirmed, or finalized")
        if self.sig_verify and self.replace_recent_blockhash:
            raise ValueError(
                "sig_verify and replace_recent_blockhash cannot both be enabled"
            )
        if self.min_context_slot is not None and self.min_context_slot < 0:
            raise ValueError("min_context_slot must be non-negative")
        if self.max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1")
        if self.queue_max < 1:
            raise ValueError("queue_max must be >= 1")
        if not math.isfinite(self.drain_timeout_s) or self.drain_timeout_s < 0:
            raise ValueError("drain_timeout_s must be a non-negative finite number")
        if self.enabled and not (self.api_key or _endpoint_api_key(normalized)):
            raise ValueError(
                "Shyft API key is required when the simulation observer is enabled"
            )

    @property
    def secret_values(self) -> tuple[str, ...]:
        values = [self.api_key, _endpoint_api_key(self.endpoint)]
        return tuple(dict.fromkeys(value for value in values if value))

    @property
    def public_endpoint(self) -> str:
        return _public_endpoint(self.endpoint)

    def request_endpoint(self) -> str:
        return _request_endpoint(self.endpoint, self.api_key)

    def request_config(self) -> dict[str, Any]:
        config: dict[str, Any] = {
            "encoding": "base64",
            "commitment": self.commitment,
            "replaceRecentBlockhash": self.replace_recent_blockhash,
            "sigVerify": self.sig_verify,
            "innerInstructions": self.inner_instructions,
        }
        if self.accounts:
            config["accounts"] = {
                "encoding": "base64",
                "addresses": list(self.accounts),
            }
        if self.min_context_slot is not None:
            config["minContextSlot"] = self.min_context_slot
        return config

    def __repr__(self) -> str:
        return (
            "ShyftSimulationConfig("
            f"enabled={self.enabled!r}, "
            f"endpoint={self.public_endpoint!r}, "
            f"api_key_set={bool(self.secret_values)!r}, "
            f"output_path={str(self.output_path)!r}, "
            f"timeout_s={self.timeout_s!r}, "
            f"commitment={self.commitment!r}, "
            f"replace_recent_blockhash={self.replace_recent_blockhash!r}, "
            f"sig_verify={self.sig_verify!r}, "
            f"max_concurrency={self.max_concurrency!r}, "
            f"queue_max={self.queue_max!r})"
        )

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        run_dir: Path | None = None,
        enabled: bool | None = None,
    ) -> ShyftSimulationConfig:
        """Build config from ``SHYFT_*`` variables and the process environment.

        Process environment values win over the supplied mapping, matching the
        rest of the project. The API key is never included in error messages.
        """
        source: Mapping[str, str] = env or {}

        def get(name: str, default: str = "") -> str:
            return str(source.get(name) or os.environ.get(name) or default).strip()

        enabled_value = (
            enabled
            if enabled is not None
            else _parse_bool(
                "SHYFT_SIMULATION_ENABLED",
                get("SHYFT_SIMULATION_ENABLED", "0"),
                False,
            )
        )
        output_raw = get("SHYFT_SIMULATION_OUTPUT_PATH")
        if output_raw:
            output_path = Path(output_raw)
        elif run_dir is not None:
            output_path = Path(run_dir) / OUTPUT_FILENAME
        else:
            output_path = Path(OUTPUT_FILENAME)
        min_slot_raw = get("SHYFT_SIMULATION_MIN_CONTEXT_SLOT")
        min_context_slot = (
            _parse_int("SHYFT_SIMULATION_MIN_CONTEXT_SLOT", min_slot_raw, 0)
            if min_slot_raw
            else None
        )
        return cls(
            enabled=enabled_value,
            endpoint=get("SHYFT_RPC_URL", DEFAULT_ENDPOINT),
            api_key=get("SHYFT_API_KEY"),
            output_path=output_path,
            timeout_s=_parse_float("SHYFT_SIMULATION_TIMEOUT_S", get("SHYFT_SIMULATION_TIMEOUT_S"), 10.0),
            commitment=get("SHYFT_SIMULATION_COMMITMENT", "confirmed"),
            replace_recent_blockhash=_parse_bool(
                "SHYFT_SIMULATION_REPLACE_RECENT_BLOCKHASH",
                get("SHYFT_SIMULATION_REPLACE_RECENT_BLOCKHASH", "1"),
                True,
            ),
            sig_verify=_parse_bool(
                "SHYFT_SIMULATION_SIG_VERIFY",
                get("SHYFT_SIMULATION_SIG_VERIFY", "0"),
                False,
            ),
            inner_instructions=_parse_bool(
                "SHYFT_SIMULATION_INNER_INSTRUCTIONS",
                get("SHYFT_SIMULATION_INNER_INSTRUCTIONS", "1"),
                True,
            ),
            accounts=tuple(
                part.strip()
                for part in get("SHYFT_SIMULATION_ACCOUNTS").split(",")
                if part.strip()
            ),
            min_context_slot=min_context_slot,
            max_concurrency=_parse_int(
                "SHYFT_SIMULATION_CONCURRENCY",
                get("SHYFT_SIMULATION_CONCURRENCY", "1"),
                1,
            ),
            queue_max=_parse_int(
                "SHYFT_SIMULATION_QUEUE_MAX",
                get("SHYFT_SIMULATION_QUEUE_MAX", "256"),
                256,
            ),
            drain_timeout_s=_parse_float(
                "SHYFT_SIMULATION_DRAIN_TIMEOUT_S",
                get("SHYFT_SIMULATION_DRAIN_TIMEOUT_S", "5"),
                5.0,
            ),
        )


def shyft_config_from_env(
    env: Mapping[str, str] | None = None,
    *,
    run_dir: Path | None = None,
    enabled: bool | None = None,
) -> ShyftSimulationConfig:
    """Module-level alias for :meth:`ShyftSimulationConfig.from_env`."""
    return ShyftSimulationConfig.from_env(env, run_dir=run_dir, enabled=enabled)


shyft_simulation_config_from_env = shyft_config_from_env


@dataclass(frozen=True, slots=True)
class SimulationRequest:
    """An already-constructed transaction to simulate, plus provenance."""

    transaction_b64: str
    mint: str
    side: str
    transaction_source: str
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.transaction_b64, str):
            raise ValueError("transaction_b64 must be a base64 string")
        transaction = self.transaction_b64.strip()
        if not transaction:
            raise ValueError("transaction_b64 must not be empty")
        try:
            raw = base64.b64decode(transaction, validate=True)
        except Exception as exc:  # noqa: BLE001 - invalid payload
            raise ValueError("transaction_b64 must be valid base64") from exc
        if not raw:
            raise ValueError("transaction_b64 must decode to a non-empty transaction")
        mint = str(self.mint or "").strip()
        if not mint:
            raise ValueError("mint must not be empty")
        side = str(self.side or "").strip().lower()
        if side not in ("buy", "sell"):
            raise ValueError("side must be 'buy' or 'sell'")
        source = str(self.transaction_source or "").strip()
        if source not in TRANSACTION_SOURCES:
            raise ValueError(
                "transaction_source must be one of: "
                + ", ".join(sorted(TRANSACTION_SOURCES))
            )
        if not isinstance(self.metadata, dict):
            raise ValueError("metadata must be a dictionary")
        object.__setattr__(self, "transaction_b64", transaction)
        object.__setattr__(self, "mint", mint)
        object.__setattr__(self, "side", side)
        object.__setattr__(self, "transaction_source", source)

    @property
    def transaction_bytes(self) -> int:
        return len(base64.b64decode(self.transaction_b64, validate=True))

    @property
    def transaction_sha256(self) -> str:
        raw = base64.b64decode(self.transaction_b64, validate=True)
        return hashlib.sha256(raw).hexdigest()


def _sanitize_text(text: str, secrets: tuple[str, ...]) -> str:
    result = str(text)
    for secret in secrets:
        if secret:
            result = result.replace(secret, "[REDACTED]")
    result = _API_KEY_QUERY_RE.sub(r"\1[REDACTED]", result)
    if len(result) > _MAX_ERROR_CHARS:
        result = result[:_MAX_ERROR_CHARS] + "...[truncated]"
    return result


def _sanitize(value: Any, secrets: tuple[str, ...]) -> Any:
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            key_text = str(key)
            lowered = key_text.lower()
            if any(part in lowered for part in _SENSITIVE_KEY_PARTS):
                cleaned[key_text] = "[REDACTED]"
            else:
                cleaned[key_text] = _sanitize(item, secrets)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [_sanitize(item, secrets) for item in value]
    if isinstance(value, str):
        return _sanitize_text(value, secrets)
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    return _sanitize_text(str(value), secrets)


def _error_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        return str(value)


def _as_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _mapping_get_any(mapping: Any, names: tuple[str, ...]) -> tuple[bool, Any]:
    if not isinstance(mapping, dict):
        return False, None
    for name in names:
        if name in mapping:
            return True, mapping[name]
    return False, None


def _first_field(
    containers: list[dict[str, Any]], names: tuple[str, ...]
) -> tuple[bool, Any]:
    for container in containers:
        found, value = _mapping_get_any(container, names)
        if found:
            return True, value
    return False, None


def _response_fields(result: dict[str, Any], value: dict[str, Any]) -> dict[str, Any]:
    meta = value.get("meta")
    containers = [value]
    if isinstance(meta, dict):
        containers.append(meta)
    containers.append(result)

    found, units = _first_field(
        containers, ("unitsConsumed", "computeUnitsConsumed", "units_consumed")
    )
    found_logs, logs = _first_field(containers, ("logs", "simulation_logs"))
    found_inner, inner = _first_field(
        containers, ("innerInstructions", "inner_instructions")
    )
    found_pre, pre_balances = _first_field(
        containers, ("preTokenBalances", "pre_token_balances")
    )
    found_post, post_balances = _first_field(
        containers, ("postTokenBalances", "post_token_balances")
    )
    found_accounts, accounts = _first_field(containers, ("accounts",))
    found_replacement, replacement = _first_field(
        containers, ("replacementBlockhash", "replacement_blockhash")
    )
    found_loaded, loaded_size = _first_field(
        containers, ("loadedAccountsDataSize", "loaded_accounts_data_size")
    )
    found_return, return_data = _first_field(
        containers, ("returnData", "return_data")
    )
    return {
        "units_consumed": _as_int(units) if found else None,
        "simulation_logs": (
            [str(item) for item in logs] if found_logs and isinstance(logs, list)
            else []
        ),
        "inner_instructions": inner if found_inner else None,
        "pre_token_balances": pre_balances if found_pre else None,
        "post_token_balances": post_balances if found_post else None,
        "accounts": accounts if found_accounts else None,
        "replacement_blockhash": replacement if found_replacement else None,
        "loaded_accounts_data_size": (
            _as_int(loaded_size) if found_loaded else None
        ),
        "return_data": return_data if found_return else None,
    }


def _parse_transport_response(status_code: int, body_text: str) -> dict[str, Any]:
    """Convert one Shyft HTTP response into observation status fields."""
    if status_code != 200:
        return {
            "http_status": status_code,
            "rpc_error": None,
            "simulation_status": "rpc_http_error",
            "simulation_error": f"HTTP {status_code}",
            "rpc_response_error": body_text[:500] if body_text else None,
        }
    try:
        payload = json.loads(body_text)
    except ValueError:
        return {
            "http_status": status_code,
            "rpc_error": None,
            "simulation_status": "invalid_response",
            "simulation_error": "Shyft response is not valid JSON",
        }
    if not isinstance(payload, dict):
        return {
            "http_status": status_code,
            "rpc_error": None,
            "simulation_status": "invalid_response",
            "simulation_error": "Shyft response is not a JSON object",
        }
    if payload.get("error") is not None:
        rpc_error = payload.get("error")
        return {
            "http_status": status_code,
            "rpc_error": rpc_error,
            "simulation_status": "rpc_error",
            "simulation_error": _error_text(rpc_error) or "JSON-RPC error",
        }
    result = payload.get("result")
    if not isinstance(result, dict):
        return {
            "http_status": status_code,
            "rpc_error": None,
            "simulation_status": "invalid_response",
            "simulation_error": "Shyft response has no result object",
        }
    context = result.get("context")
    context = context if isinstance(context, dict) else {}
    value = result.get("value")
    if not isinstance(value, dict):
        return {
            "http_status": status_code,
            "rpc_error": None,
            "context_slot": _as_int(context.get("slot")),
            "context_api_version": context.get("apiVersion"),
            "simulation_status": "invalid_response",
            "simulation_error": "Shyft result has no value object",
        }
    fields = _response_fields(result, value)
    err = value.get("err")
    failed = err is not None
    return {
        "http_status": status_code,
        "rpc_error": None,
        "context_slot": _as_int(context.get("slot")),
        "context_api_version": context.get("apiVersion"),
        "simulation_status": "failed" if failed else "success",
        "simulation_error": _error_text(err) if failed else None,
        **fields,
    }


class ObserverLifecycleState(str, Enum):
    """Explicit one-way lifecycle for the observer and its writer executor."""

    OPEN = "OPEN"
    CLOSING = "CLOSING"
    CLOSED = "CLOSED"


@dataclass(slots=True)
class _ActiveObservation:
    request: SimulationRequest
    task: asyncio.Task[Any] | None
    source: str


class ShyftSimulationObserver:
    """Append-only Shyft simulation recorder with an optional async queue.

    ``observe()`` performs one simulation and writes one record. ``enqueue()``
    is the non-blocking integration point for a paper execution path: it only
    places a bounded job on a queue and never changes the caller's fill or
    decision. All durable disk work (recovery scanning, JSONL writes and
    ``fsync``) is executed on a dedicated single-thread writer executor so no
    caller or event-loop coroutine performs synchronous disk I/O.
    """

    def __init__(
        self,
        config: ShyftSimulationConfig,
        *,
        client: httpx.AsyncClient | None = None,
        clock: Callable[[], int] | None = None,
    ) -> None:
        self.config = config
        self._client = client
        self._owns_client = client is None
        self._clock = clock or (lambda: int(time.time() * 1000))
        self._queue: asyncio.Queue[tuple[str, SimulationRequest] | None] = (
            asyncio.Queue(maxsize=config.queue_max)
        )
        self._workers: list[asyncio.Task[Any]] = []
        self._started = False
        self._state = ObserverLifecycleState.OPEN
        self._active_observations: dict[str, _ActiveObservation] = {}
        self._queued_observations: dict[str, SimulationRequest] = {}
        self._idle_event = asyncio.Event()
        self._idle_event.set()
        self._close_done = asyncio.Event()
        self._loaded = False
        self._seen: set[str] = set()
        self._existing: dict[str, dict[str, Any]] = {}
        self._state_lock = threading.RLock()
        self._io_executor: ThreadPoolExecutor | None = None
        self._load_future: Future[None] | None = None
        self._health: Counter[str] = Counter()

    @property
    def output_path(self) -> Path:
        return self.config.output_path

    @property
    def lifecycle_state(self) -> ObserverLifecycleState:
        with self._state_lock:
            return self._state

    def _refresh_idle_locked(self) -> None:
        if self._active_observations or self._queued_observations:
            self._idle_event.clear()
        else:
            self._idle_event.set()

    def _register_active(
        self,
        observation_id: str,
        request: SimulationRequest,
        *,
        source: str,
        task: asyncio.Task[Any] | None,
    ) -> None:
        with self._state_lock:
            self._queued_observations.pop(observation_id, None)
            self._active_observations[observation_id] = _ActiveObservation(
                request=request,
                task=task,
                source=source,
            )
            self._refresh_idle_locked()

    def _unregister_active(self, observation_id: str) -> None:
        with self._state_lock:
            self._active_observations.pop(observation_id, None)
            self._refresh_idle_locked()

    def _check_observe_state_locked(self, *, reserved: bool) -> None:
        if self._state is ObserverLifecycleState.CLOSED or (
            self._state is ObserverLifecycleState.CLOSING and not reserved
        ):
            raise RuntimeError("Shyft simulation observer is closed")

    def health(self) -> dict[str, int]:
        with self._state_lock:
            return dict(self._health)

    def _inc_health(self, key: str, amount: int = 1) -> None:
        with self._state_lock:
            self._health[key] += amount

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self.config.timeout_s)
        return self._client

    def _ensure_io_started(self) -> Future[None]:
        """Create the writer executor and schedule recovery without blocking.

        ``ThreadPoolExecutor.submit`` only enqueues the task; the recovery scan
        itself runs on the dedicated writer thread. Because the executor has one
        worker, recovery is guaranteed to finish before any queued append.
        """
        with self._state_lock:
            if self._io_executor is None:
                if self._state is not ObserverLifecycleState.OPEN:
                    raise RuntimeError("Shyft simulation observer is closed")
                self._io_executor = ThreadPoolExecutor(
                    max_workers=1, thread_name_prefix="shyft-simulation-writer"
                )
            if self._load_future is None:
                self._load_future = self._io_executor.submit(
                    self._load_existing_records
                )
            return self._load_future

    def _load_existing_records(self) -> None:
        """Load existing observation ids so restarts and retries are idempotent.

        Runs only on the writer executor thread. Corrupt or partial JSONL lines
        are counted and ignored; they are never rewritten or removed. Loading
        is tolerant because the file is an append-only measurement log.
        """
        seen: set[str] = set()
        existing: dict[str, dict[str, Any]] = {}
        bad_lines = 0
        recovered = 0
        read_errors = 0
        path = self.config.output_path
        try:
            with path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        record = json.loads(line)
                    except ValueError:
                        bad_lines += 1
                        continue
                    if not isinstance(record, dict):
                        bad_lines += 1
                        continue
                    observation_id = record.get("observation_id")
                    if not observation_id:
                        continue
                    key = str(observation_id)
                    seen.add(key)
                    existing[key] = record
                    recovered += 1
        except FileNotFoundError:
            pass
        except OSError as exc:
            read_errors += 1
            LOGGER.warning(
                "could not read prior Shyft simulation records: %s",
                type(exc).__name__,
            )
        with self._state_lock:
            self._seen.update(seen)
            self._existing.update(existing)
            self._health["recovery_bad_lines"] += bad_lines
            self._health["recovered_records"] += recovered
            if read_errors:
                self._health["recovery_read_errors"] += read_errors
            self._loaded = True

    async def _ensure_recovered_async(self) -> None:
        future = self._ensure_io_started()
        if not future.done():
            # Shield the shared recovery future from cancellation of one caller.
            await asyncio.shield(asyncio.wrap_future(future))
        else:
            future.result()

    def _reserve(self, observation_id: str) -> bool:
        with self._state_lock:
            if observation_id in self._seen:
                return False
            self._seen.add(observation_id)
            return True

    async def _ensure_started(self) -> None:
        if self._started:
            if self.lifecycle_state is not ObserverLifecycleState.OPEN:
                raise RuntimeError("Shyft simulation observer is closed")
            return
        with self._state_lock:
            if self._state is not ObserverLifecycleState.OPEN:
                raise RuntimeError("Shyft simulation observer is closed")
            self._started = True
        self._ensure_io_started()
        for index in range(self.config.max_concurrency):
            self._workers.append(
                asyncio.create_task(
                    self._worker(), name=f"shyft-simulation-{index}"
                )
            )

    @staticmethod
    def _base_row(
        config: ShyftSimulationConfig,
        request: SimulationRequest,
        observation_id: str,
    ) -> dict[str, Any]:
        return {
            "schema": SCHEMA,
            "observation_id": observation_id,
            "mint": request.mint,
            "side": request.side,
            "transaction_source": request.transaction_source,
            "transaction_sha256": request.transaction_sha256,
            "transaction_bytes": request.transaction_bytes,
            "metadata": dict(request.metadata),
            "observer_endpoint": config.public_endpoint,
            "request_config": config.request_config(),
            "latency_scope": LATENCY_SCOPE,
            "simulation_requested_ms": None,
            "simulation_completed_ms": None,
            "response_latency_ms": None,
            "http_status": None,
            "context_slot": None,
            "context_api_version": None,
            "simulation_status": None,
            "simulation_error": None,
            "rpc_error": None,
            "units_consumed": None,
            "simulation_logs": [],
            "inner_instructions": None,
            "pre_token_balances": None,
            "post_token_balances": None,
            "accounts": None,
            "replacement_blockhash": None,
            "loaded_accounts_data_size": None,
            "return_data": None,
        }

    def _append_sync(self, record: dict[str, Any]) -> bool:
        """Serialize and durably append one record on the writer thread."""
        clean = _sanitize(record, self.config.secret_values)
        line = json.dumps(
            clean, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )
        with self._state_lock:
            loaded = self._loaded
        if not loaded:
            self._load_existing_records()
        observation_id = clean.get("observation_id")
        if observation_id:
            key = str(observation_id)
            with self._state_lock:
                if key in self._existing:
                    self._health["skipped_duplicate"] += 1
                    return True
        try:
            self.config.output_path.parent.mkdir(parents=True, exist_ok=True)
            with self.config.output_path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
                handle.flush()
                os.fsync(handle.fileno())
        except OSError as exc:
            with self._state_lock:
                self._health["write_errors"] += 1
                if observation_id:
                    self._seen.discard(str(observation_id))
            LOGGER.warning(
                "Shyft simulation record write failed: %s",
                type(exc).__name__,
            )
            return False
        if observation_id:
            key = str(observation_id)
            with self._state_lock:
                self._seen.add(key)
                self._existing[key] = clean
        return True

    def _submit_append(self, record: dict[str, Any]) -> Future[bool]:
        with self._state_lock:
            if self._state is ObserverLifecycleState.CLOSED:
                raise RuntimeError("Shyft simulation observer is closed")
            if self._io_executor is None:
                if self._state is not ObserverLifecycleState.OPEN:
                    raise RuntimeError("Shyft simulation observer is closed")
                self._ensure_io_started()
            executor = self._io_executor
        if executor is None:  # pragma: no cover - guarded above
            raise RuntimeError("Shyft writer executor is not available")
        return executor.submit(self._append_sync, record)

    async def _append_async(self, record: dict[str, Any]) -> bool:
        future = self._submit_append(record)
        # A cancelled observer task must not cancel an already-submitted
        # durable append; close() waits for the writer barrier before returning.
        return await asyncio.shield(asyncio.wrap_future(future))

    def _record_not_run(
        self,
        request: SimulationRequest,
        observation_id: str,
        *,
        status: str,
        error: str,
        requested_ms: int | None = None,
    ) -> bool:
        """Schedule a terminal row asynchronously; never writes inline."""
        row = self._base_row(self.config, request, observation_id)
        now = self._clock()
        row.update(
            {
                "simulation_requested_ms": requested_ms,
                "simulation_completed_ms": now,
                "response_latency_ms": None,
                "simulation_status": status,
                "simulation_error": error,
            }
        )
        try:
            self._submit_append(row)
        except RuntimeError:
            return False
        return True

    async def observe(
        self,
        request: SimulationRequest,
        *,
        observation_id: str | None = None,
        _reserved: bool = False,
        _tracked_active: bool = False,
    ) -> dict[str, Any]:
        """Simulate one constructed transaction and append its observation.

        An explicit ``observation_id`` that already has a durable record is
        idempotent: the existing record is returned without another RPC call.
        Recovery and persistence are awaited asynchronously on the writer
        thread, so the event loop is never blocked by disk I/O.
        """
        if not self.config.enabled:
            raise RuntimeError("Shyft simulation observer is disabled")
        with self._state_lock:
            self._check_observe_state_locked(reserved=_reserved)
        if not isinstance(request, SimulationRequest):
            raise TypeError("request must be a SimulationRequest")

        terminal_id: str | None = observation_id if _tracked_active else None
        tracked_here = False
        row_started = False
        append_submitted = False
        requested_ms: int | None = None
        try:
            await self._ensure_recovered_async()
            existing: dict[str, Any] | None = None
            pending_duplicate = False
            with self._state_lock:
                self._check_observe_state_locked(reserved=_reserved)
                if observation_id is not None:
                    found = self._existing.get(observation_id)
                    if found is not None:
                        self._health["skipped_duplicate"] += 1
                        existing = found
                    elif observation_id in self._seen and not _reserved:
                        self._health["skipped_duplicate"] += 1
                        pending_duplicate = True
                    elif observation_id not in self._seen:
                        self._seen.add(observation_id)
                    oid = observation_id
                else:
                    oid = uuid.uuid4().hex
                    self._seen.add(oid)
            if existing is not None:
                return _sanitize(existing, self.config.secret_values)
            if pending_duplicate:
                raise RuntimeError(
                    f"observation_id {observation_id!r} is already pending"
                )
            terminal_id = oid
            if not _tracked_active:
                self._register_active(
                    oid,
                    request,
                    source="direct",
                    task=asyncio.current_task(),
                )
                tracked_here = True
            row_started = True
            row = self._base_row(self.config, request, oid)
            requested_ms = self._clock()
            row["simulation_requested_ms"] = requested_ms
            started = time.perf_counter()
            body = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "simulateTransaction",
                "params": [request.transaction_b64, self.config.request_config()],
            }
            response_fields: dict[str, Any]
            try:
                client = await self._get_client()
                response = await client.post(
                    self.config.request_endpoint(),
                    json=body,
                    timeout=self.config.timeout_s,
                )
            except httpx.TimeoutException:
                response_fields = {
                    "simulation_status": "timeout",
                    "simulation_error": "Shyft simulateTransaction timed out",
                }
            except httpx.HTTPError as exc:
                response_fields = {
                    "simulation_status": "rpc_network_error",
                    "simulation_error": f"{type(exc).__name__}: {exc}",
                }
            except Exception as exc:  # noqa: BLE001 - observation must survive
                response_fields = {
                    "simulation_status": "observer_error",
                    "simulation_error": f"{type(exc).__name__}: {exc}",
                }
            else:
                response_fields = _parse_transport_response(
                    response.status_code, response.text
                )
            completed_ms = self._clock()
            latency_ms = max(0, int((time.perf_counter() - started) * 1_000))
            row.update(response_fields)
            row["simulation_completed_ms"] = completed_ms
            row["response_latency_ms"] = latency_ms
            append_submitted = True
            persisted = await self._append_async(row)
            status = str(row.get("simulation_status") or "unknown")
            with self._state_lock:
                self._health["completed"] += 1
                self._health[status] += 1
                if not persisted:
                    self._health["unpersisted"] += 1
            return _sanitize(row, self.config.secret_values)
        except asyncio.CancelledError:
            if (
                (row_started or _tracked_active)
                and not append_submitted
                and terminal_id is not None
            ):
                state = self.lifecycle_state
                if state is ObserverLifecycleState.CLOSING:
                    status = "interrupted_shutdown"
                    error = "observer closed before active simulation completed"
                    metric = "interrupted_shutdown"
                else:
                    status = "not_run_cancelled"
                    error = "observation cancelled before simulation completed"
                    metric = "cancelled"
                scheduled = self._record_not_run(
                    request,
                    terminal_id,
                    status=status,
                    error=error,
                    requested_ms=requested_ms,
                )
                if scheduled:
                    self._inc_health(metric)
            raise
        finally:
            if tracked_here and terminal_id is not None:
                self._unregister_active(terminal_id)

    async def enqueue(
        self,
        request: SimulationRequest,
        *,
        observation_id: str | None = None,
    ) -> str | None:
        """Queue a simulation without blocking the caller's trade path.

        Returns the observation id when queued, or ``None`` when disabled,
        closing, or the bounded queue is full. Recovery, simulation and writes
        happen asynchronously off the caller/event-loop path.
        """
        if not self.config.enabled:
            self._inc_health("skipped_disabled")
            return None
        if not isinstance(request, SimulationRequest):
            raise TypeError("request must be a SimulationRequest")
        with self._state_lock:
            if self._state is not ObserverLifecycleState.OPEN:
                self._inc_health("dropped_closing")
                return None
        try:
            await self._ensure_started()
        except Exception as exc:  # noqa: BLE001 - observer must not affect paper
            self._inc_health("start_failed")
            LOGGER.warning(
                "Shyft simulation observer failed to start: %s", type(exc).__name__
            )
            return None
        observation_id = observation_id or uuid.uuid4().hex
        queue_full = False
        with self._state_lock:
            if self._state is not ObserverLifecycleState.OPEN:
                self._inc_health("dropped_closing")
                return None
            if not self._reserve(observation_id):
                self._inc_health("dropped_duplicate")
                return None
            try:
                self._queue.put_nowait((observation_id, request))
            except asyncio.QueueFull:
                queue_full = True
            else:
                self._queued_observations[observation_id] = request
                self._refresh_idle_locked()
        if queue_full:
            self._inc_health("dropped_queue_full")
            self._record_not_run(
                request,
                observation_id,
                status="not_run_queue_full",
                error="observer queue is full",
            )
            return None
        self._inc_health("enqueued")
        return observation_id

    async def _worker(self) -> None:
        while True:
            item = await self._queue.get()
            try:
                if item is None:
                    return
                observation_id, request = item
                task = asyncio.current_task()
                self._register_active(
                    observation_id,
                    request,
                    source="queue",
                    task=task,
                )
                try:
                    await self.observe(
                        request,
                        observation_id=observation_id,
                        _reserved=True,
                        _tracked_active=True,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - worker must survive
                    self._inc_health("worker_errors")
                    # Log only the type: transport errors can echo a URL key.
                    LOGGER.warning(
                        "Shyft simulation worker failed: %s", type(exc).__name__
                    )
                finally:
                    self._unregister_active(observation_id)
            finally:
                self._queue.task_done()

    async def _cancel_tasks(self, tasks: list[asyncio.Task[Any]]) -> None:
        current = asyncio.current_task()
        unique: list[asyncio.Task[Any]] = []
        seen: set[int] = set()
        for task in tasks:
            if task is None or task is current or task.done():
                continue
            marker = id(task)
            if marker in seen:
                continue
            seen.add(marker)
            unique.append(task)
        for task in unique:
            task.cancel()
        if unique:
            await asyncio.gather(*unique, return_exceptions=True)

    async def _cancel_workers_async(self) -> None:
        await self._cancel_tasks(list(self._workers))
        self._workers.clear()

    async def _interrupt_active_async(self) -> None:
        with self._state_lock:
            active_tasks = [
                active.task
                for active in self._active_observations.values()
                if active.task is not None
            ]
        await self._cancel_tasks(active_tasks + list(self._workers))
        self._workers.clear()

    def _mark_queued_shutdown(self) -> None:
        while True:
            try:
                item = self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            try:
                if item is None:
                    continue
                observation_id, request = item
                with self._state_lock:
                    self._queued_observations.pop(observation_id, None)
                    self._refresh_idle_locked()
                scheduled = self._record_not_run(
                    request,
                    observation_id,
                    status="not_run_shutdown",
                    error="observer closed before simulation ran",
                )
                if scheduled:
                    self._inc_health("dropped_shutdown")
            finally:
                self._queue.task_done()
        # Defensive cleanup for any queued tracker not present in the queue.
        with self._state_lock:
            stale = list(self._queued_observations.items())
            self._queued_observations.clear()
            self._refresh_idle_locked()
        for observation_id, request in stale:
            scheduled = self._record_not_run(
                request,
                observation_id,
                status="not_run_shutdown",
                error="observer closed before simulation ran",
            )
            if scheduled:
                self._inc_health("dropped_shutdown")

    async def _drain_io_async(self) -> None:
        # Stop accepting new writer submissions before waiting for the barrier.
        # A submission racing close sees CLOSING with no executor and is
        # rejected instead of recreating a writer thread after closure.
        with self._state_lock:
            executor = self._io_executor
            self._io_executor = None
        if executor is None:
            return
        try:
            barrier = executor.submit(lambda: None)
            await asyncio.wrap_future(barrier)
        finally:
            executor.shutdown(wait=False)

    async def close(self, timeout_s: float | None = None) -> None:
        """Bounded drain, explicit terminal records, then close owned clients.

        The drain timeout bounds waiting for active simulations and queued
        work. On expiry, queued observations are marked ``not_run_shutdown``
        and active observations are cancelled and recorded as
        ``interrupted_shutdown``. Already-submitted writer work and those
        terminal records are then flushed through the writer barrier before
        the observer enters ``CLOSED``.
        """
        with self._state_lock:
            if self._state is ObserverLifecycleState.CLOSED:
                return
            if self._state is ObserverLifecycleState.CLOSING:
                wait_for_existing_close = True
            else:
                self._state = ObserverLifecycleState.CLOSING
                wait_for_existing_close = False
        if wait_for_existing_close:
            await self._close_done.wait()
            return

        timeout = (
            self.config.drain_timeout_s if timeout_s is None else timeout_s
        )
        timeout = max(0.0, float(timeout))
        timed_out = False
        try:
            if not self._idle_event.is_set():
                try:
                    await asyncio.wait_for(
                        self._idle_event.wait(), timeout=timeout
                    )
                except asyncio.TimeoutError:
                    timed_out = True
                    self._inc_health("drain_timeout")
            if timed_out:
                await self._interrupt_active_async()
                self._mark_queued_shutdown()
            else:
                await self._cancel_workers_async()
            await self._drain_io_async()
            if self._owns_client and self._client is not None:
                await self._client.aclose()
                self._client = None
        finally:
            with self._state_lock:
                self._state = ObserverLifecycleState.CLOSED
                self._close_done.set()
            self._inc_health("closed")



def build_parser() -> Any:
    """Parser for the standalone one-transaction observer CLI."""
    import argparse

    parser = argparse.ArgumentParser(
        description=(
            "Simulate one already-constructed transaction through Shyft and "
            "append the result to execution_simulation.jsonl (read-only)."
        )
    )
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    parser.add_argument("--transaction-b64", default=None)
    parser.add_argument(
        "--transaction-file",
        type=Path,
        default=None,
        help="file containing base64 transaction bytes; '-' reads stdin",
    )
    parser.add_argument("--mint", required=True)
    parser.add_argument("--side", required=True, choices=("buy", "sell"))
    parser.add_argument(
        "--source", required=True, choices=sorted(TRANSACTION_SOURCES)
    )
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument(
        "--metadata-json",
        default="{}",
        help="optional JSON object with non-secret provenance labels",
    )
    return parser


async def _run_cli(args: Any) -> dict[str, Any]:
    import sys

    from config import read_env_file

    if bool(args.transaction_b64) == (args.transaction_file is not None):
        raise SystemExit(
            "provide exactly one of --transaction-b64 or --transaction-file"
        )
    if args.transaction_b64:
        transaction = args.transaction_b64
    elif str(args.transaction_file) == "-":
        transaction = "".join(sys.stdin.read().split())
    else:
        transaction = "".join(args.transaction_file.read_text(encoding="utf-8").split())
    try:
        metadata = json.loads(args.metadata_json)
    except ValueError as exc:
        raise SystemExit("--metadata-json must be valid JSON") from exc
    if not isinstance(metadata, dict):
        raise SystemExit("--metadata-json must be a JSON object")
    env = read_env_file(args.env_file)
    config = shyft_config_from_env(env, enabled=True)
    if args.output is not None:
        config = ShyftSimulationConfig(
            enabled=True,
            endpoint=config.endpoint,
            api_key=config.api_key,
            output_path=args.output,
            timeout_s=config.timeout_s,
            commitment=config.commitment,
            replace_recent_blockhash=config.replace_recent_blockhash,
            sig_verify=config.sig_verify,
            inner_instructions=config.inner_instructions,
            accounts=tuple(config.accounts),
            min_context_slot=config.min_context_slot,
            max_concurrency=config.max_concurrency,
            queue_max=config.queue_max,
            drain_timeout_s=config.drain_timeout_s,
        )
    request = SimulationRequest(
        transaction_b64=transaction,
        mint=args.mint,
        side=args.side,
        transaction_source=args.source,
        metadata=metadata,
    )
    observer = ShyftSimulationObserver(config)
    try:
        return await observer.observe(request)
    finally:
        await observer.close()


def main(argv: list[str] | None = None) -> int:
    # httpx logs complete request URLs at INFO, and Shyft's RPC URL carries the
    # API key as a query parameter. Keep that logger off the default path.
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    args = build_parser().parse_args(argv)
    try:
        row = asyncio.run(_run_cli(args))
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"Shyft simulation observer failed: {type(exc).__name__}")
        return 2
    print(json.dumps(row, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    raise SystemExit(main())
