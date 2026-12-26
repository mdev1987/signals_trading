"""Raw PumpAPI event normalization with explicit provenance and counters."""

from __future__ import annotations

import hashlib
import math
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from execution_simulator import RELEVANT_ACTIONS, snapshot_from_event
from stream_migrate_lane import WSOL_MINT, canonical_notional_sol, to_float


@dataclass(slots=True)
class NormalizationStats:
    counters: Counter[str] = field(default_factory=Counter)

    def add(self, key: str, amount: int = 1) -> None:
        self.counters[key] += amount

    def to_dict(self) -> dict[str, int]:
        return dict(sorted(self.counters.items()))


def timestamp_ms(event: dict[str, Any]) -> int | None:
    """Archive event timestamp only; localTimestamp is never a timing input."""
    value = event.get("timestamp")
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return int(value)
    if isinstance(value, str) and value.strip():
        try:
            return int(float(value.strip()))
        except ValueError:
            return None
    return None


def local_timestamp_ms(event: dict[str, Any]) -> int | None:
    value = event.get("localTimestamp")
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return int(value)
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return None


def normalize_event(
    event: Any,
    *,
    stats: NormalizationStats | None = None,
    source_file: str | None = None,
    source_line: int | None = None,
    sequence: int = 0,
    include_raw: bool = False,
    attach_snapshot: bool = False,
) -> dict[str, Any] | None:
    """Return one canonical normalized event record.

    Raw archive fields are kept on disk unchanged by the ingestion cache; this
    function extracts the canonical fields needed by the strategy and simulator
    and preserves the original event when ``include_raw`` is requested.
    Missing or malformed fields are counted, never silently coerced.
    """
    if not isinstance(event, dict):
        if stats is not None:
            stats.add("not_object")
        return None

    ts = timestamp_ms(event)
    if ts is None:
        if stats is not None:
            stats.add("missing_or_invalid_timestamp")
        return None

    action = event.get("action")
    action_text = str(action).strip().lower() if action is not None else ""
    if not action_text:
        if stats is not None:
            stats.add("missing_action")
        return None

    mint = event.get("mint")
    mint_text = str(mint).strip() if mint is not None else ""
    pool = event.get("pool")
    pool_text = str(pool).strip().lower() if pool is not None else ""
    pool_id = event.get("poolId")
    pool_id_text = str(pool_id).strip() if pool_id is not None else ""
    quote_mint = event.get("quoteMint")
    quote_mint_text = str(quote_mint).strip() if quote_mint is not None else ""
    signature = event.get("signature")
    block = event.get("block")

    record: dict[str, Any] = {
        "timestamp_ms": ts,
        "local_timestamp_ms": local_timestamp_ms(event),
        "local_timestamp_note": "provenance_only_never_bot_latency",
        "signature": str(signature) if signature is not None and str(signature) else None,
        "block": block if isinstance(block, int) and not isinstance(block, bool) else None,
        "slot": event.get("slot") if isinstance(event.get("slot"), int) else None,
        "transaction_index": event.get("transactionIndex")
        if isinstance(event.get("transactionIndex"), int)
        else None,
        "index": event.get("index") if isinstance(event.get("index"), int) else None,
        "inner_index": event.get("innerIndex")
        if isinstance(event.get("innerIndex"), int)
        else None,
        "action": action_text,
        "direction": action_text if action_text in ("buy", "sell") else None,
        "mint": mint_text or None,
        "pool": pool_text or None,
        "pool_id": pool_id_text or None,
        "quote_mint": quote_mint_text or None,
        "tx_signer": str(event.get("txSigner")) if event.get("txSigner") else None,
        "token_amount": to_float(event.get("tokenAmount")),
        "quote_amount": to_float(event.get("quoteAmount")),
        "notional_sol": canonical_notional_sol(event),
        "price_sol": (
            to_float(event.get("priceSol"))
            if to_float(event.get("priceSol")) is not None
            else (
                to_float(event.get("price"))
                if quote_mint_text == WSOL_MINT
                else None
            )
        ),
        "quote_price_sol": to_float(event.get("quotePriceSol")),
        "pool_fee_rate": to_float(event.get("poolFeeRate")),
        "sol_route_fee_rate": to_float(event.get("solRouteFeeRate")),
        "tokens_in_pool": to_float(event.get("tokensInPool")),
        "quote_in_pool": to_float(event.get("quoteInPool")),
        "virtual_tokens_in_pool": to_float(event.get("virtualTokensInPool")),
        "virtual_quote_in_pool": to_float(event.get("virtualQuoteInPool")),
        "v_tokens_in_bonding_curve": to_float(
            event.get("vTokensInBondingCurve")
        ),
        "v_quote_in_bonding_curve": to_float(event.get("vQuoteInBondingCurve")),
        "market_cap_sol": (
            to_float(event.get("marketCapSol"))
            if to_float(event.get("marketCapSol")) is not None
            else (
                to_float(event.get("marketCapQuote"))
                if quote_mint_text == WSOL_MINT
                else None
            )
        ),
        "decimals": event.get("decimals")
        if isinstance(event.get("decimals"), int)
        else None,
        "token_program": event.get("tokenProgram"),
        "source_file": source_file,
        "source_line": source_line,
        "sequence": int(sequence),
    }

    if record["mint"] is None:
        if stats is not None:
            stats.add("missing_mint")
    if record["notional_sol"] is None and action_text in ("buy", "sell"):
        if stats is not None:
            stats.add("missing_trade_notional")
    if action_text in ("buy", "sell"):
        if record["price_sol"] is None:
            if stats is not None:
                stats.add("missing_or_invalid_price")
        if not record["pool_id"]:
            if stats is not None:
                stats.add("missing_pool_id")
        if not record["quote_mint"]:
            if stats is not None:
                stats.add("missing_quote_mint")

    snapshot = None
    if action_text in RELEVANT_ACTIONS:
        snapshot = snapshot_from_event(event)
        if snapshot is None:
            if stats is not None:
                stats.add("snapshot_not_built")
        else:
            record.update(
                {
                    "snapshot_reserve_model": snapshot.reserve_model,
                    "snapshot_unsupported_reason": snapshot.unsupported_reason,
                    "effective_token_reserve": snapshot.token_reserve,
                    "effective_quote_reserve": snapshot.quote_reserve,
                    "effective_fee_rate": snapshot.fee_rate,
                    "snapshot_pool_fee_rate": snapshot.pool_fee_rate,
                    "snapshot_quote_price_sol": snapshot.quote_price_sol,
                    "snapshot_price_sol": snapshot.price_sol,
                }
            )
            if snapshot.unsupported_reason:
                if stats is not None:
                    stats.add(f"unsupported_snapshot:{snapshot.unsupported_reason}")
    elif action_text == "transfer":
        if stats is not None:
            stats.add("transfer_event")
    else:
        if stats is not None:
            stats.add(f"action:{action_text}")

    if attach_snapshot and snapshot is not None:
        record["_snapshot"] = snapshot
    if include_raw:
        record["raw_event"] = dict(event)
    return record


def line_fingerprint(line: bytes) -> bytes:
    return hashlib.blake2b(line.strip(), digest_size=16).digest()


def raw_line_sha256(line: bytes) -> str:
    return hashlib.sha256(line.strip()).hexdigest()


__all__ = [
    "NormalizationStats",
    "timestamp_ms",
    "local_timestamp_ms",
    "normalize_event",
    "line_fingerprint",
    "raw_line_sha256",
    "WSOL_MINT",
]
