"""Frozen Pump.fun AMM migration strategy replay (read-only).

Mirrors the frozen research state machine in ``v9_stop_study.replay`` with the
explicit research baseline in :class:`FrozenStrategyConfig`:

* migration trigger: WSOL-quoted, ``quoteInPool >= min_liquidity_sol`` and the
  pool is in ``allowed_pools`` (``pump-amm``);
* first qualifying BUY print for the mint, matching the migration ``poolId``;
* a 150 ms decision deadline measured from the migration trigger (never the
  prints' ``localTimestamp``);
* first-print bounds ``min_first_print_sol <= notional < max_first_print_sol``;
* optional pool snapshot / transaction collection for the direct-pool engine.

The state machine is deliberately independent of paper/live code. It only
imports pure helpers from ``stream_migrate_lane`` and snapshot parsing from
``execution_simulator``.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from execution_simulator import RELEVANT_ACTIONS, PoolSnapshot, snapshot_from_event
from stream_migrate_lane import (
    WSOL_MINT,
    canonical_notional_sol,
    is_liquidity_candidate,
    pick_exit_price,
    to_float,
    trade_return,
)

from .config import FrozenStrategyConfig


@dataclass(slots=True)
class PendingEntry:
    mint: str
    trigger_ts: int
    expires_ts: int
    liquidity_sol: float
    pool: str
    mcap_sol: float | None
    quote_mint: str
    pool_id: str


@dataclass(slots=True)
class OpenPosition:
    mint: str
    trigger_ts: int
    entry_ts: int
    entry_px: float
    liquidity_sol: float
    pool: str
    mcap_sol: float | None
    first_print_sol: float
    pool_id: str
    quote_mint: str
    hold_ms: int
    first_print_signer: str | None = None
    marks: list[tuple[int, float]] = field(default_factory=list)
    foreign_prints: int = 0
    unknown_pool_prints: int = 0
    signature: str | None = None

    @property
    def deadline_ts(self) -> int:
        return self.entry_ts + self.hold_ms


@dataclass(slots=True)
class Decision:
    """One accepted frozen-strategy entry decision."""

    mint: str
    pool: str
    pool_id: str
    quote_mint: str
    trigger_ts: int
    decision_ts: int
    entry_px: float
    liquidity_sol: float
    mcap_sol: float | None
    first_print_sol: float
    hold_ms: int
    first_print_signer: str | None = None
    signature: str | None = None
    marks: tuple[tuple[int, float], ...] = ()
    foreign_prints: int = 0
    unknown_pool_prints: int = 0

    @property
    def decision_delay_ms(self) -> int:
        return self.decision_ts - self.trigger_ts

    @property
    def deadline_ts(self) -> int:
        return self.decision_ts + self.hold_ms

    @property
    def key(self) -> tuple[str, int, int, str]:
        return (self.mint, self.trigger_ts, self.decision_ts, self.pool_id)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mint": self.mint,
            "pool": self.pool,
            "pool_id": self.pool_id,
            "quote_mint": self.quote_mint,
            "trigger_ts": self.trigger_ts,
            "decision_ts": self.decision_ts,
            "entry_px": self.entry_px,
            "liquidity_sol": self.liquidity_sol,
            "mcap_sol": self.mcap_sol,
            "first_print_sol": self.first_print_sol,
            "hold_ms": self.hold_ms,
            "decision_delay_ms": self.decision_delay_ms,
            "first_print_signer": self.first_print_signer,
            "signature": self.signature,
            "marks_n": len(self.marks),
            "foreign_prints": self.foreign_prints,
            "unknown_pool_prints": self.unknown_pool_prints,
        }


@dataclass(slots=True)
class StrategyReplay:
    hold_ms: int
    decisions: list[Decision]
    skips: dict[str, int]
    censored: int
    events: int
    last_ts: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "hold_ms": self.hold_ms,
            "decisions": len(self.decisions),
            "skips": dict(self.skips),
            "censored": self.censored,
            "events": self.events,
            "last_ts": self.last_ts,
        }


class _HoldStateMachine:
    """One independent strategy instance for a single holding period."""

    def __init__(self, strategy: FrozenStrategyConfig, hold_ms: int) -> None:
        self.strategy = strategy
        self.hold_ms = int(hold_ms)
        self.pending: dict[str, PendingEntry] = {}
        self.open_positions: dict[str, OpenPosition] = {}
        self.completed: list[OpenPosition] = []
        self.skips: Counter[str] = Counter()
        self.events = 0
        self.last_ts = 0

    def _finalize(self, position: OpenPosition) -> None:
        self.completed.append(position)
        self.open_positions.pop(position.mint, None)

    def _close_due(self, now_ms: int) -> None:
        for position in list(self.open_positions.values()):
            if position.deadline_ts <= now_ms:
                self._finalize(position)

    def consume(self, event: dict[str, Any]) -> None:
        self.events += 1
        action = event.get("action")
        if action not in ("migrate", "buy", "sell"):
            return
        ts = event.get("timestamp")
        if not isinstance(ts, int) or isinstance(ts, bool):
            return
        self.last_ts = max(self.last_ts, ts)
        mint = event.get("mint")
        if not mint:
            return

        if action in ("buy", "sell"):
            position = self.open_positions.get(mint)
            if position is not None:
                px = to_float(event.get("priceSol"))
                if px is not None and px > 0:
                    event_pool_id = str(event.get("poolId") or "").strip()
                    if not event_pool_id:
                        position.unknown_pool_prints += 1
                    elif event_pool_id != position.pool_id:
                        position.foreign_prints += 1
                    else:
                        position.marks.append((ts, px))
            self._close_due(ts)

        if action == "migrate":
            liquidity = to_float(event.get("quoteInPool"))
            quote_mint = event.get("quoteMint")
            if quote_mint != WSOL_MINT:
                self.skips["non_wsol_quote"] += 1
                return
            if not is_liquidity_candidate(
                liquidity,
                str(event.get("pool") or ""),
                min_liquidity_sol=self.strategy.min_liquidity_sol,
                allowed_pools=self.strategy.allowed_pools,
                quote_mint=quote_mint,
            ):
                self.skips["liquidity_or_pool"] += 1
                return
            pool_id = str(event.get("poolId") or "").strip()
            if not pool_id:
                self.skips["missing_pool_id"] += 1
                return
            if mint in self.open_positions or mint in self.pending:
                self.skips["already_open"] += 1
                return
            if (
                len(self.open_positions) + len(self.pending)
                >= self.strategy.max_open
            ):
                self.skips["max_open"] += 1
                return
            self.pending[mint] = PendingEntry(
                mint=mint,
                trigger_ts=ts,
                expires_ts=ts + self.strategy.entry_window_ms,
                liquidity_sol=float(liquidity or 0.0),
                pool=str(event.get("pool") or ""),
                mcap_sol=to_float(event.get("marketCapSol")),
                quote_mint=str(quote_mint),
                pool_id=pool_id,
            )
            return

        if action != "buy":
            return
        waiting = self.pending.get(mint)
        if waiting is None:
            return
        event_pool_id = str(event.get("poolId") or "").strip()
        if not event_pool_id:
            self.skips["entry_unknown_pool_print"] += 1
            return
        if event_pool_id != waiting.pool_id:
            self.skips["entry_foreign_pool_print"] += 1
            return
        deadline = waiting.trigger_ts + self.strategy.entry_deadline_ms
        if ts > deadline or ts > waiting.expires_ts:
            self.pending.pop(mint, None)
            self.skips["entry_window_expired"] += 1
            return
        notional = canonical_notional_sol(event)
        px = to_float(event.get("priceSol"))
        if notional is None or px is None or px <= 0:
            return
        if notional < self.strategy.min_notional_sol:
            return
        if (
            self.strategy.min_first_print_sol > 0
            and notional < self.strategy.min_first_print_sol
        ):
            self.pending.pop(mint, None)
            self.skips["first_print_too_small"] += 1
            return
        if (
            self.strategy.max_first_print_sol > 0
            and notional >= self.strategy.max_first_print_sol
        ):
            self.pending.pop(mint, None)
            self.skips["first_print_too_large"] += 1
            return
        self.pending.pop(mint, None)
        self.open_positions[mint] = OpenPosition(
            mint=mint,
            trigger_ts=waiting.trigger_ts,
            entry_ts=ts,
            entry_px=px,
            liquidity_sol=waiting.liquidity_sol,
            pool=waiting.pool,
            mcap_sol=waiting.mcap_sol,
            first_print_sol=notional,
            pool_id=waiting.pool_id,
            quote_mint=waiting.quote_mint,
            hold_ms=self.hold_ms,
            first_print_signer=(
                str(event.get("txSigner")) if event.get("txSigner") else None
            ),
            marks=[(ts, px)],
            signature=(
                str(event.get("signature")) if event.get("signature") else None
            ),
        )

    def finish(self) -> StrategyReplay:
        self._close_due(self.last_ts)
        censored = len(self.open_positions)
        decisions: list[Decision] = []
        for position in self.completed:
            decisions.append(
                Decision(
                    mint=position.mint,
                    pool=position.pool,
                    pool_id=position.pool_id,
                    quote_mint=position.quote_mint,
                    trigger_ts=position.trigger_ts,
                    decision_ts=position.entry_ts,
                    entry_px=position.entry_px,
                    liquidity_sol=position.liquidity_sol,
                    mcap_sol=position.mcap_sol,
                    first_print_sol=position.first_print_sol,
                    hold_ms=self.hold_ms,
                    first_print_signer=position.first_print_signer,
                    signature=position.signature,
                    marks=tuple(position.marks),
                    foreign_prints=position.foreign_prints,
                    unknown_pool_prints=position.unknown_pool_prints,
                )
            )
        decisions.sort(
            key=lambda item: (
                item.decision_ts,
                item.mint,
                item.trigger_ts,
                item.pool_id,
            )
        )
        return StrategyReplay(
            hold_ms=self.hold_ms,
            decisions=decisions,
            skips=dict(sorted(self.skips.items())),
            censored=censored,
            events=self.events,
            last_ts=self.last_ts,
        )


@dataclass(slots=True)
class CollectedCorpus:
    """Per-mint pool snapshots and transaction timeline collected once."""

    snapshots_by_mint: dict[str, list[PoolSnapshot]] = field(default_factory=dict)
    transactions_by_mint: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    events: int = 0
    duplicate_snapshots: int = 0

    def add_snapshot(self, snapshot: PoolSnapshot) -> None:
        self.snapshots_by_mint.setdefault(snapshot.mint, []).append(snapshot)

    def add_transaction(self, event: dict[str, Any]) -> None:
        mint = event.get("mint")
        ts = event.get("timestamp")
        if not mint or not isinstance(ts, int) or isinstance(ts, bool):
            return
        signature = event.get("signature")
        block = event.get("block")
        action = event.get("action")
        self.transactions_by_mint.setdefault(str(mint), []).append(
            {
                "mint": str(mint),
                "timestamp_ms": ts,
                "signature": str(signature) if signature else None,
                "block": block if isinstance(block, int) else None,
                "action": str(action) if action else None,
            }
        )


def replay_strategy_multi(
    events: Iterable[dict[str, Any]],
    strategy: FrozenStrategyConfig,
    hold_periods_ms: Sequence[int],
    *,
    collect: CollectedCorpus | None = None,
) -> dict[int, StrategyReplay]:
    """Run several holding-period state machines in one pass over events.

    The entry decisions for a fixed holding period are independent of latency
    scenarios; each accepted decision is later replayed through the execution
    model with its configured delays.
    """
    holds = sorted({int(h) for h in hold_periods_ms})
    if not holds:
        raise ValueError("at least one holding period is required")
    machines = {hold: _HoldStateMachine(strategy, hold) for hold in holds}
    for event in events:
        if not isinstance(event, dict):
            continue
        if collect is not None:
            collect.events += 1
            snapshot = snapshot_from_event(event)
            if snapshot is not None:
                collect.add_snapshot(snapshot)
            if event.get("action") in RELEVANT_ACTIONS:
                collect.add_transaction(event)
        for machine in machines.values():
            machine.consume(event)
    return {hold: machine.finish() for hold, machine in machines.items()}


def replay_strategy(
    events: Iterable[dict[str, Any]],
    strategy: FrozenStrategyConfig,
    *,
    hold_ms: int | None = None,
    collect: CollectedCorpus | None = None,
) -> StrategyReplay:
    """Single holding-period convenience wrapper around :func:`replay_strategy_multi`."""
    hold = int(hold_ms if hold_ms is not None else strategy.horizon_ms)
    return replay_strategy_multi(events, strategy, [hold], collect=collect)[hold]


def pick_exit_print(
    marks: Iterable[tuple[int, float]],
    deadline_ms: int,
    *,
    freshness_ms: int,
) -> tuple[int, float] | None:
    """Last pool-matching print at/before ``deadline_ms`` and freshness check."""
    best: tuple[int, float] | None = None
    for ts, px in marks:
        if ts <= deadline_ms and (best is None or ts >= best[0]):
            best = (ts, px)
    if best is None or deadline_ms - best[0] > freshness_ms:
        return None
    return best


def evaluate_print_mark(
    decision: Decision,
    strategy: FrozenStrategyConfig,
    *,
    hold_ms: int | None = None,
    fee: float | None = None,
    freshness_ms: int | None = None,
) -> dict[str, Any]:
    """Frozen print-mark evaluation of one decision (zero execution model)."""
    hold = int(hold_ms if hold_ms is not None else decision.hold_ms)
    deadline = decision.decision_ts + hold
    exit_px = pick_exit_price(
        decision.marks,
        deadline,
        freshness_ms=(
            int(freshness_ms)
            if freshness_ms is not None
            else strategy.freshness_ms
        ),
    )
    exit_print = (
        pick_exit_print(
            decision.marks,
            deadline,
            freshness_ms=(
                int(freshness_ms)
                if freshness_ms is not None
                else strategy.freshness_ms
            ),
        )
        if exit_px is not None
        else None
    )
    if exit_print is not None:
        exit_mark_ts: int | None = exit_print[0]
        exit_reason = "horizon"
    else:
        exit_mark_ts = None
        exit_reason = "write_off"
    ret, pnl = trade_return(
        decision.entry_px,
        exit_px,
        fee=float(fee if fee is not None else strategy.fee),
        notional_sol=strategy.notional_sol,
    )
    # Match v9_stop_study.simulate_exit: horizon boundary is the exit_ts even
    # when the last mark occurred earlier.
    return {
        "entry_fill_ts": decision.decision_ts,
        "entry_px": decision.entry_px,
        "exit_ts": deadline,
        "exit_decision_ts": deadline,
        "exit_print_ts": exit_mark_ts,
        "exit_px": exit_px,
        "exit_reason": exit_reason,
        "gross_return": (
            exit_px / decision.entry_px - 1.0 if exit_px is not None else -1.0
        ),
        "return_pct": ret,
        "pnl_sol": pnl,
        "fee_sol": strategy.notional_sol
        * float(fee if fee is not None else strategy.fee)
        * 2.0,
    }


__all__ = [
    "Decision",
    "StrategyReplay",
    "CollectedCorpus",
    "replay_strategy",
    "replay_strategy_multi",
    "pick_exit_print",
    "evaluate_print_mark",
    "pick_exit_price",
    "trade_return",
]
