"""Direct-pool fill simulation reusing the project's ExecutionSimulator."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Any, Iterable

from execution_simulator import (
    ExecutionSimulator,
    FillResult,
    PoolSnapshot,
    direct_buy_quote,
    direct_sell_quote,
)


class InMemoryExecutionSimulator(ExecutionSimulator):
    """ExecutionSimulator fed from pre-parsed historical PoolSnapshots.

    All shadow-reserve, fee, strict-timestamp, stale-state and pricing rules
    are inherited unchanged from :class:`execution_simulator.ExecutionSimulator`.
    Only the snapshot iterator is in-memory so the same rules can price many
    independent scenarios over one compact candidate timeline.
    """

    def __init__(
        self,
        snapshots: Iterable[PoolSnapshot],
        *,
        max_state_age_ms: int | None = 60_000,
        max_price_impact_bps: float | None = None,
        min_curve_slope_quote: float = 0.01,
    ) -> None:
        super().__init__(
            Path("<in-memory-replay>"),
            max_state_age_ms=max_state_age_ms,
            max_price_impact_bps=max_price_impact_bps,
            min_curve_slope_quote=min_curve_slope_quote,
        )
        self._snapshots = iter(snapshots)

    def _read_next_snapshot(self) -> PoolSnapshot | None:
        while True:
            try:
                snapshot = next(self._snapshots)
            except StopIteration:
                self._eof = True
                return None
            self._line_index += 1
            self.stats["events_read"] += 1
            if snapshot.timestamp_ms < self._last_event_timestamp_ms:
                raise ValueError(
                    "Candidate pool snapshots are not timestamp ordered at "
                    f"index {self._line_index}: {snapshot.timestamp_ms} < "
                    f"{self._last_event_timestamp_ms}"
                )
            self._last_event_timestamp_ms = snapshot.timestamp_ms
            return snapshot


def fill_to_dict(fill: FillResult) -> dict[str, Any]:
    return asdict(fill)


def fill_summary(fill: FillResult) -> dict[str, Any]:
    return {
        "status": fill.status,
        "reason": fill.reason,
        "timestamp_ms": fill.timestamp_ms,
        "amount": fill.amount,
        "pool": fill.pool,
        "reserve_model": fill.reserve_model,
        "state_timestamp_ms": fill.state_timestamp_ms,
        "state_age_ms": fill.state_age_ms,
        "reference_spot_price": fill.reference_spot_price,
        "token_amount": fill.token_amount,
        "quote_gross": fill.quote_gross,
        "quote_fee": fill.quote_fee,
        "quote_net": fill.quote_net,
        "average_price_quote_per_token": fill.average_price_quote_per_token,
        "price_impact_bps": fill.price_impact_bps,
        "fee_rate": fill.fee_rate,
        "pool_fee_rate": fill.pool_fee_rate,
        "quote_price_sol": fill.quote_price_sol,
        "reserve_token_before": fill.reserve_token_before,
        "reserve_quote_before": fill.reserve_quote_before,
        "reserve_token_after": fill.reserve_token_after,
        "reserve_quote_after": fill.reserve_quote_after,
        "signature": fill.signature,
    }


def simulate_direct_roundtrip(
    snapshots: Iterable[PoolSnapshot],
    *,
    mint: str,
    pool_id: str,
    entry_exec_ts: int,
    exit_exec_ts: int,
    notional_sol: float,
    max_state_age_ms: int | None = 60_000,
) -> dict[str, Any]:
    """Simulate a 0.2 SOL buy then exact-token sell on archival reserves.

    Returns explicit entry/exit fill records. If the entry is not filled, the
    exit is not attempted. If the entry fills, the sell amount is exactly the
    token amount returned by the entry fill; the same simulator state (and
    shadow-reserve deltas between the two execution timestamps) is used.
    """
    snapshots = list(snapshots)
    sim = InMemoryExecutionSimulator(
        snapshots,
        max_state_age_ms=max_state_age_ms,
    )
    buy = sim.execute(
        order_id="entry",
        timestamp_ms=int(entry_exec_ts),
        mint=mint,
        pool_id=pool_id,
        side="buy",
        amount=float(notional_sol),
    )
    result: dict[str, Any] = {
        "entry": fill_summary(buy),
        "entry_status": buy.status,
        "entry_reason": buy.reason,
        "tokens_bought": buy.token_amount if buy.status == "filled" else None,
        "exit": None,
        "exit_status": "not_attempted",
        "exit_reason": None,
        "tokens_sold": None,
        "simulator_stats": dict(sim.stats),
    }
    if buy.status != "filled":
        return result
    assert buy.token_amount is not None and buy.token_amount > 0
    sell = sim.execute(
        order_id="exit",
        timestamp_ms=int(exit_exec_ts),
        mint=mint,
        pool_id=pool_id,
        side="sell",
        amount=buy.token_amount,
    )
    result.update(
        {
            "exit": fill_summary(sell),
            "exit_status": sell.status,
            "exit_reason": sell.reason,
            "tokens_sold": buy.token_amount if sell.status == "filled" else None,
            "simulator_stats": dict(sim.stats),
        }
    )
    return result


def direct_quote_reference(
    snapshot: dict[str, Any] | PoolSnapshot,
    *,
    notional_sol: float,
) -> dict[str, Any]:
    """Convenience wrapper exposing the project's direct quote helpers."""
    if isinstance(snapshot, PoolSnapshot):
        token_reserve = snapshot.token_reserve
        quote_reserve = snapshot.quote_reserve
        fee_rate = snapshot.fee_rate
        quote_price_sol = snapshot.quote_price_sol or 1.0
    else:
        token_reserve = snapshot.get("token_reserve")
        quote_reserve = snapshot.get("quote_reserve")
        fee_rate = snapshot.get("fee_rate")
        quote_price_sol = snapshot.get("quote_price_sol") or 1.0
    if token_reserve is None or quote_reserve is None or fee_rate is None:
        raise ValueError("snapshot lacks effective reserves/fee_rate")
    buy = direct_buy_quote(
        float(token_reserve),
        float(quote_reserve),
        float(fee_rate),
        float(notional_sol),
        quote_price_sol=float(quote_price_sol),
    )
    token_after = float(token_reserve) - buy["token_out"]
    quote_after = float(quote_reserve) + buy["quote_net_sol"] / float(
        quote_price_sol
    )
    sell = direct_sell_quote(
        token_after,
        quote_after,
        float(fee_rate),
        buy["token_out"],
        quote_price_sol=float(quote_price_sol),
    )
    return {"buy": buy, "sell": sell}


__all__ = [
    "InMemoryExecutionSimulator",
    "fill_to_dict",
    "fill_summary",
    "simulate_direct_roundtrip",
    "direct_quote_reference",
]
