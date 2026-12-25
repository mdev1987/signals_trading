"""Execution-model engine for historical research.

Turns accepted frozen-strategy decisions into modeled print-mark or direct-pool
round trips. Direct-pool fills reuse ``ExecutionSimulator`` and the project's
constant-product quote formulas; they are *modeled* fills from archival pool
reserves, never historical Jupiter fills.

Timing model (no double counting):

* Entry decision point is the first qualifying BUY print timestamp.
* ``entry_exec_ts = decision_ts + entry_strategy_delay + entry_feed_latency +
  entry_execution_latency``.
* If the entry execution lands inside a suspected bundle cluster it is deferred
  to one millisecond past the cluster; it is never inserted inside a bundle.
* Holding starts from the actual (post-bundle-adjustment) entry execution:
  ``exit_decision_ts = entry_exec_ts + hold_ms``.
* ``exit_exec_ts = exit_decision_ts + exit_strategy_delay + exit_feed_latency +
  exit_execution_latency``, again deferred outside a suspected bundle cluster.
"""

from __future__ import annotations

import hashlib
import bisect
import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

import zstandard

from execution_simulator import PoolSnapshot

from .bundle import (
    BundleCluster,
    BundleTransaction,
    adjust_execution_timestamp,
    detect_bundle_clusters,
)
from .config import ResearchConfig
from .ingest import iter_filtered_raw_events
from .normalize import NormalizationStats, normalize_event
from .pool_sim import InMemoryExecutionSimulator, fill_summary, simulate_direct_roundtrip
from .replay import (
    CollectedCorpus,
    Decision,
    StrategyReplay,
    evaluate_print_mark,
    replay_strategy_multi,
)
from .scenarios import Scenario

try:
    import orjson

    def _dumps(value: Any) -> bytes:
        return orjson.dumps(value)

except ImportError:  # pragma: no cover
    def _dumps(value: Any) -> bytes:
        return json.dumps(value, separators=(",", ":")).encode("utf-8")


PROVENANCE_PRINT = "measured_archive_print_mark_not_jupiter_fill"
PROVENANCE_DIRECT = "reconstructed_modeled_direct_pool_fill_not_jupiter_fill"
PROVENANCE_LATENCY = "modeled_latency_components_not_measured"
PROVENANCE_BUNDLE = "suspected_bundle_heuristic_not_proof"


@dataclass(slots=True)
class LoadedCorpus:
    replays_by_hold: dict[int, StrategyReplay]
    snapshots_by_mint: dict[str, list[PoolSnapshot]]
    timestamps_by_mint: dict[str, list[int]]
    clusters_by_mint: dict[str, list[BundleCluster]]
    normalization_stats: dict[str, int]
    normalized_output: dict[str, Any] | None
    parse_stats: dict[str, int]
    raw_events_seen: int
    pool_snapshots_by_key: dict[tuple[str, str], list[PoolSnapshot]] = field(
        default_factory=dict
    )
    pool_timestamps_by_key: dict[tuple[str, str], list[int]] = field(
        default_factory=dict
    )


def _validate_hold_periods(
    replays_by_hold: dict[int, StrategyReplay],
    scenarios: Iterable[Scenario],
) -> None:
    for scenario in scenarios:
        if scenario.execution_model == "direct_pool":
            if scenario.hold_ms not in replays_by_hold:
                raise ValueError(
                    f"scenario {scenario.name} requires replay hold "
                    f"{scenario.hold_ms}ms, not in {sorted(replays_by_hold)}"
                )


def load_corpus_and_replay(
    cache_files: Sequence[Path],
    config: ResearchConfig,
    hold_periods_ms: Sequence[int],
    *,
    normalized_path: Path | None = None,
) -> LoadedCorpus:
    """Stream candidate events once: normalize, replay all holds, collect state."""
    holds = sorted({int(h) for h in hold_periods_ms} | {int(config.strategy.horizon_ms)})
    collected = CollectedCorpus()
    parse_stats: Counter[str] = Counter()
    normalization = NormalizationStats()

    zstd_handle: Any = None
    zstd_writer: Any = None
    normalized_sha = hashlib.sha256()
    normalized_rows = 0
    normalized_size = 0
    normalized_unsupported = 0
    if normalized_path is not None:
        normalized_path.parent.mkdir(parents=True, exist_ok=True)
        normalized_path.unlink(missing_ok=True)
        zstd_handle = normalized_path.open("wb")
        zstd_writer = zstandard.ZstdCompressor(level=3).stream_writer(
            zstd_handle, closefd=False
        )

    def event_stream() -> Iterable[dict[str, Any]]:
        nonlocal normalized_rows, normalized_size, normalized_unsupported
        sequence = 0
        for event in iter_filtered_raw_events(
            cache_files,
            dedupe_window_ms=config.dedupe_window_ms,
            stats=parse_stats,
        ):
            if zstd_writer is not None:
                normalized = normalize_event(
                    event,
                    stats=normalization,
                    sequence=sequence,
                )
                sequence += 1
                if normalized is not None:
                    if normalized.get("snapshot_unsupported_reason"):
                        normalized_unsupported += 1
                    payload = _dumps(normalized) + b"\n"
                    normalized_sha.update(payload)
                    normalized_size += len(payload)
                    normalized_rows += 1
                    zstd_writer.write(payload)
            yield event

    try:
        replays_by_hold = replay_strategy_multi(
            event_stream(),
            config.strategy,
            holds,
            collect=collected,
        )
    finally:
        if zstd_writer is not None:
            zstd_writer.flush()
            if zstd_handle is not None:
                zstd_handle.flush()
                import os

                os.fsync(zstd_handle.fileno())
                zstd_handle.close()

    raw_seen = collected.events
    decision_mints: set[str] = set()
    for replay in replays_by_hold.values():
        decision_mints.update(decision.mint for decision in replay.decisions)

    snapshots_by_mint: dict[str, list[PoolSnapshot]] = {}
    timestamps_by_mint: dict[str, list[int]] = {}
    pool_snapshots_by_key: dict[tuple[str, str], list[PoolSnapshot]] = {}
    pool_timestamps_by_key: dict[tuple[str, str], list[int]] = {}
    decision_pool_keys: set[tuple[str, str]] = set()
    for replay in replays_by_hold.values():
        for decision in replay.decisions:
            decision_pool_keys.add((decision.mint, decision.pool_id))
    for mint in sorted(decision_mints):
        snapshots = list(collected.snapshots_by_mint.get(mint, ()))
        snapshots.sort(key=lambda item: item.timestamp_ms)
        snapshots_by_mint[mint] = snapshots
        timestamps_by_mint[mint] = [item.timestamp_ms for item in snapshots]
    for mint, pool_id in sorted(decision_pool_keys):
        # Restrict to the decision's pool id so the simulator's first
        # snapshots (the slice starting point) are for that exact pool and
        # unrelated pools of the same mint can never hide state.
        snapshots = [
            item
            for item in snapshots_by_mint.get(mint, ())
            if item.pool_id == pool_id
        ]
        pool_snapshots_by_key[(mint, pool_id)] = snapshots
        pool_timestamps_by_key[(mint, pool_id)] = [
            item.timestamp_ms for item in snapshots
        ]

    if config.bundle.enabled:
        tx_items: list[BundleTransaction] = []
        for mint in decision_mints:
            for row in collected.transactions_by_mint.get(mint, ()):
                tx_items.append(
                    BundleTransaction(
                        mint=row["mint"],
                        timestamp_ms=int(row["timestamp_ms"]),
                        signature=row.get("signature"),
                        block=row.get("block"),
                        action=row.get("action"),
                    )
                )
        all_clusters = detect_bundle_clusters(tx_items, config.bundle)
        clusters_by_mint: dict[str, list[BundleCluster]] = {}
        for cluster in all_clusters:
            clusters_by_mint.setdefault(cluster.mint, []).append(cluster)
    else:
        clusters_by_mint = {}

    normalized_manifest: dict[str, Any] | None = None
    if normalized_path is not None:
        from .ingest import sha256_file

        normalized_manifest = {
            "schema": "historical_research_normalized_events_v1",
            "path": str(normalized_path),
            "raw_events_seen": raw_seen,
            "normalized_rows": normalized_rows,
            "normalized_unsupported_snapshots": normalized_unsupported,
            "uncompressed_bytes": normalized_size,
            "uncompressed_sha256": normalized_sha.hexdigest(),
            "compressed_size": normalized_path.stat().st_size,
            "compressed_sha256": sha256_file(normalized_path),
            "normalization_stats": normalization.to_dict(),
            "parse_stats": dict(sorted(parse_stats.items())),
            "preserves_raw_events_in_filtered_cache": True,
            "local_timestamp_note": (
                "localTimestamp is preserved for provenance only and never "
                "used as bot latency"
            ),
        }

    return LoadedCorpus(
        replays_by_hold=replays_by_hold,
        snapshots_by_mint=snapshots_by_mint,
        timestamps_by_mint=timestamps_by_mint,
        clusters_by_mint=clusters_by_mint,
        normalization_stats=normalization.to_dict(),
        normalized_output=normalized_manifest,
        parse_stats=dict(sorted(parse_stats.items())),
        raw_events_seen=raw_seen,
        pool_snapshots_by_key=pool_snapshots_by_key,
        pool_timestamps_by_key=pool_timestamps_by_key,
    )


def _base_row(
    decision: Decision,
    scenario: Scenario,
) -> dict[str, Any]:
    return {
        "scenario": scenario.name,
        "scenario_key": list(scenario.key),
        "stage": scenario.stage,
        "execution_model": scenario.execution_model,
        "provenance": (
            PROVENANCE_PRINT
            if scenario.execution_model == "print_mark"
            else PROVENANCE_DIRECT
        ),
        "latency_provenance": (
            PROVENANCE_LATENCY
            if scenario.execution_model == "direct_pool"
            else "zero_delay_baseline"
        ),
        "bundle_provenance": (
            PROVENANCE_BUNDLE
            if scenario.execution_model == "direct_pool" and scenario.bundle_guard
            else "bundle_guard_disabled_or_print_baseline"
        ),
        "decision_key": "|".join(
            [
                decision.mint,
                str(decision.trigger_ts),
                str(decision.decision_ts),
                decision.pool_id,
            ]
        ),
        "mint": decision.mint,
        "pool": decision.pool,
        "pool_id": decision.pool_id,
        "quote_mint": decision.quote_mint,
        "trigger_ts": decision.trigger_ts,
        "entry_decision_ts": decision.decision_ts,
        "decision_delay_ms": decision.decision_delay_ms,
        "entry_print_px": decision.entry_px,
        "liquidity_sol": decision.liquidity_sol,
        "mcap_sol": decision.mcap_sol,
        "first_print_sol": decision.first_print_sol,
        "first_print_signer": decision.first_print_signer,
        "hold_ms": scenario.hold_ms,
        "entry_strategy_delay_ms": scenario.entry_strategy_delay_ms,
        "exit_strategy_delay_ms": scenario.exit_strategy_delay_ms,
        "entry_feed_latency_ms": scenario.entry_feed_latency_ms,
        "entry_execution_latency_ms": scenario.entry_execution_latency_ms,
        "exit_feed_latency_ms": scenario.exit_feed_latency_ms,
        "exit_execution_latency_ms": scenario.exit_execution_latency_ms,
        "entry_total_latency_ms": scenario.entry_total_latency_ms,
        "exit_total_latency_ms": scenario.exit_total_latency_ms,
        "bundle_guard": bool(scenario.bundle_guard),
        "entry_decision_anchor": "first_qualifying_buy_print_not_migration",
    }


def simulate_print_mark_rows(
    decisions: Sequence[Decision],
    config: ResearchConfig,
    scenario: Scenario,
) -> list[dict[str, Any]]:
    """Frozen zero-delay print-mark baseline rows (no execution model)."""
    strategy = config.strategy
    rows: list[dict[str, Any]] = []
    for decision in decisions:
        mark = evaluate_print_mark(
            decision,
            strategy,
            hold_ms=decision.hold_ms,
            fee=strategy.fee,
            freshness_ms=strategy.freshness_ms,
        )
        row = _base_row(decision, scenario)
        deadline = decision.decision_ts + decision.hold_ms
        capped_ret = float(mark["return_pct"])
        frictionless_pnl = strategy.notional_sol * capped_ret
        fee_cost = max(0.0, frictionless_pnl - float(mark["pnl_sol"]))
        row.update(
            {
                "entry_filled": True,
                "exit_attempted": True,
                "exit_filled": mark["exit_px"] is not None,
                "closed": True,
                "entry_status": "modeled_print_entry",
                "entry_reason": None,
                "exit_status": (
                    "modeled_print_exit"
                    if mark["exit_px"] is not None
                    else "write_off"
                ),
                "exit_reason": mark["exit_reason"],
                "entry_target_ts": decision.decision_ts,
                "entry_fill_ts": decision.decision_ts,
                "exit_decision_ts": deadline,
                "exit_target_ts": deadline,
                "exit_fill_ts": deadline,
                "exit_print_ts": mark["exit_print_ts"],
                "actual_hold_ms": deadline - decision.decision_ts,
                "entry_px": mark["entry_px"],
                "exit_px": mark["exit_px"],
                "gross_return": mark["gross_return"],
                "return_pct": mark["return_pct"],
                "pnl_sol": mark["pnl_sol"],
                "fee_cost_sol": fee_cost,
                "entry_fee_sol": strategy.notional_sol * strategy.fee,
                "exit_fee_sol": max(0.0, fee_cost - strategy.notional_sol * strategy.fee),
                "entry_impact_cost_sol": 0.0,
                "exit_impact_cost_sol": 0.0,
                "entry_price_impact_bps": None,
                "exit_price_impact_bps": None,
                "entry_tokens": None,
                "entry_bundle_deferral_ms": 0,
                "exit_bundle_deferral_ms": 0,
                "entry_bundle_adjusted": False,
                "exit_bundle_adjusted": False,
                "entry_bundle_clusters_touched": 0,
                "exit_bundle_clusters_touched": 0,
                "entry_model": "frozen_print_mark",
                "exit_model": "frozen_print_mark",
                "cost_model": "flat_1.25pct_per_side_formula",
            }
        )
        rows.append(row)
    return rows


def _slice_snapshots(
    snapshots: Sequence[PoolSnapshot],
    timestamps: Sequence[int],
    *,
    entry_exec_ts: int,
    exit_exec_ts: int,
) -> list[PoolSnapshot]:
    """Minimal snapshot slice giving identical pre-entry state and path.

    Before any modeled order, shadow reserves equal raw reserves, so the last
    snapshot strictly before entry fixes the initial state. Snapshots from
    that point through the exit timestamp are enough to reproduce state updates.
    """
    if not snapshots:
        return []
    start = bisect.bisect_left(timestamps, entry_exec_ts) - 1
    if start < 0:
        start = 0
    end = bisect.bisect_right(timestamps, exit_exec_ts)
    if end <= start:
        end = min(len(snapshots), start + 1)
    return list(snapshots[start:end])


def _adjustment_summary(adjustment: dict[str, Any] | None) -> dict[str, Any] | None:
    if not adjustment:
        return None
    touched = adjustment.get("clusters_touched") or []
    first = touched[0] if touched else {}
    return {
        "original_ts": adjustment.get("original_ts"),
        "adjusted_ts": adjustment.get("adjusted_ts"),
        "deferral_ms": adjustment.get("deferral_ms"),
        "cluster_count": len(touched),
        "first_cluster_start_ts": first.get("start_ts"),
        "first_cluster_end_ts": first.get("end_ts"),
        "first_cluster_tx_count": first.get("tx_count"),
        "policy": adjustment.get("policy"),
    }


def simulate_direct_trade(
    decision: Decision,
    scenario: Scenario,
    loaded: LoadedCorpus,
    config: ResearchConfig,
) -> dict[str, Any]:
    """Replay one accepted decision through the direct-pool simulator."""
    key = (decision.mint, decision.pool_id)
    snapshots = loaded.pool_snapshots_by_key.get(key)
    timestamps = loaded.pool_timestamps_by_key.get(key)
    if snapshots is None or timestamps is None:
        snapshots = [
            item
            for item in loaded.snapshots_by_mint.get(decision.mint, ())
            if item.pool_id == decision.pool_id
        ]
        timestamps = [item.timestamp_ms for item in snapshots]
    clusters = loaded.clusters_by_mint.get(decision.mint, [])

    entry_decision_ts = decision.decision_ts
    entry_target_ts = entry_decision_ts + scenario.entry_total_latency_ms
    if scenario.bundle_guard:
        entry_exec_ts, entry_adj = adjust_execution_timestamp(
            entry_target_ts,
            clusters,
            config.bundle,
            mint=decision.mint,
        )
    else:
        entry_exec_ts, entry_adj = entry_target_ts, None

    exit_decision_ts = entry_exec_ts + int(scenario.hold_ms)
    exit_target_ts = exit_decision_ts + scenario.exit_total_latency_ms
    if scenario.bundle_guard:
        exit_exec_ts, exit_adj = adjust_execution_timestamp(
            exit_target_ts,
            clusters,
            config.bundle,
            mint=decision.mint,
        )
    else:
        exit_exec_ts, exit_adj = exit_target_ts, None

    slice_snapshots = _slice_snapshots(
        snapshots,
        timestamps,
        entry_exec_ts=entry_exec_ts,
        exit_exec_ts=exit_exec_ts,
    )
    simulated = simulate_direct_roundtrip(
        slice_snapshots,
        mint=decision.mint,
        pool_id=decision.pool_id,
        entry_exec_ts=entry_exec_ts,
        exit_exec_ts=exit_exec_ts,
        notional_sol=config.strategy.notional_sol,
        max_state_age_ms=config.max_state_age_ms,
    )

    row = _base_row(decision, scenario)
    entry = simulated.get("entry") or {}
    exit_fill = simulated.get("exit") or {}
    entry_status = str(simulated.get("entry_status") or "rejected")
    exit_status = str(simulated.get("exit_status") or "not_attempted")
    entry_filled = entry_status == "filled"
    exit_filled = exit_status == "filled"
    closed = entry_filled and exit_filled

    row.update(
        {
            "entry_filled": entry_filled,
            "exit_attempted": entry_filled,
            "exit_filled": exit_filled,
            "closed": closed,
            "entry_status": entry_status,
            "entry_reason": simulated.get("entry_reason"),
            "exit_status": exit_status,
            "exit_reason": simulated.get("exit_reason"),
            "entry_target_ts": entry_target_ts,
            "entry_fill_ts": entry_exec_ts,
            "exit_decision_ts": exit_decision_ts,
            "exit_target_ts": exit_target_ts,
            "exit_fill_ts": exit_exec_ts,
            "actual_hold_ms": (
                (exit_fill.get("timestamp_ms") or exit_exec_ts) - entry_exec_ts
                if entry_filled
                else None
            ),
            "entry_bundle_adjusted": bool(entry_adj),
            "entry_bundle_deferral_ms": (
                int(entry_adj["deferral_ms"]) if entry_adj else 0
            ),
            "entry_bundle_clusters_touched": (
                len(entry_adj["clusters_touched"]) if entry_adj else 0
            ),
            "exit_bundle_adjusted": bool(exit_adj) if entry_filled else False,
            "exit_bundle_deferral_ms": (
                int(exit_adj["deferral_ms"]) if exit_adj and entry_filled else 0
            ),
            "exit_bundle_clusters_touched": (
                len(exit_adj["clusters_touched"])
                if exit_adj and entry_filled
                else 0
            ),
            "entry_bundle_adjustment": _adjustment_summary(entry_adj),
            "exit_bundle_adjustment": _adjustment_summary(exit_adj) if entry_filled else None,
            "entry_model": "direct_constant_product_pool_model",
            "exit_model": "direct_constant_product_pool_model",
            "cost_model": "modeled_archive_pool_fee_and_curve_impact",
            "entry_tokens": simulated.get("tokens_bought"),
            "entry_px": entry.get("average_price_quote_per_token"),
            "entry_reference_spot_price": entry.get("reference_spot_price"),
            "entry_quote_gross_sol": entry.get("quote_gross"),
            "entry_fee_sol": entry.get("quote_fee"),
            "entry_quote_net_sol": entry.get("quote_net"),
            "entry_price_impact_bps": entry.get("price_impact_bps"),
            "entry_state_timestamp_ms": entry.get("state_timestamp_ms"),
            "entry_state_age_ms": entry.get("state_age_ms"),
            "entry_reserve_model": entry.get("reserve_model"),
            "entry_pool": entry.get("pool"),
            "entry_signature": entry.get("signature"),
            "entry_fee_rate": entry.get("fee_rate"),
            "entry_pool_fee_rate": entry.get("pool_fee_rate"),
            "entry_reserve_token_before": entry.get("reserve_token_before"),
            "entry_reserve_quote_before": entry.get("reserve_quote_before"),
            "entry_reserve_token_after": entry.get("reserve_token_after"),
            "entry_reserve_quote_after": entry.get("reserve_quote_after"),
            "exit_px": exit_fill.get("average_price_quote_per_token"),
            "exit_reference_spot_price": exit_fill.get("reference_spot_price"),
            "exit_quote_gross_sol": exit_fill.get("quote_gross"),
            "exit_fee_sol": exit_fill.get("quote_fee"),
            "exit_quote_net_sol": exit_fill.get("quote_net"),
            "exit_price_impact_bps": exit_fill.get("price_impact_bps"),
            "exit_state_timestamp_ms": exit_fill.get("state_timestamp_ms"),
            "exit_state_age_ms": exit_fill.get("state_age_ms"),
            "exit_reserve_model": exit_fill.get("reserve_model"),
            "exit_pool": exit_fill.get("pool"),
            "exit_signature": exit_fill.get("signature"),
            "exit_fee_rate": exit_fill.get("fee_rate"),
            "exit_pool_fee_rate": exit_fill.get("pool_fee_rate"),
            "exit_reserve_token_before": exit_fill.get("reserve_token_before"),
            "exit_reserve_quote_before": exit_fill.get("reserve_quote_before"),
            "exit_reserve_token_after": exit_fill.get("reserve_token_after"),
            "exit_reserve_quote_after": exit_fill.get("reserve_quote_after"),
            "simulator_stats": simulated.get("simulator_stats"),
        }
    )

    if closed:
        notional = float(config.strategy.notional_sol)
        entry_fee = float(entry.get("quote_fee") or 0.0)
        exit_fee = float(exit_fill.get("quote_fee") or 0.0)
        proceeds = float(exit_fill.get("quote_net") or 0.0)
        pnl = proceeds - notional
        overlay = float(scenario.overlay_fee_per_side) * notional * 2.0
        if overlay:
            pnl -= overlay
        tokens_bought = float(entry.get("token_amount") or 0.0)
        entry_spot_value = tokens_bought * float(entry.get("reference_spot_price") or 0.0)
        entry_net = float(entry.get("quote_net") or notional)
        entry_impact_cost = max(0.0, entry_net - entry_spot_value)
        exit_spot_value = tokens_bought * float(
            exit_fill.get("reference_spot_price") or 0.0
        )
        exit_gross = float(exit_fill.get("quote_gross") or 0.0)
        exit_impact_cost = max(0.0, exit_spot_value - exit_gross)
        row.update(
            {
                "return_pct": pnl / notional,
                "gross_return": (
                    (exit_gross - notional) / notional
                    if exit_gross is not None
                    else None
                ),
                "pnl_sol": pnl,
                "fee_cost_sol": entry_fee + exit_fee,
                "overlay_fee_cost_sol": overlay,
                "entry_impact_cost_sol": entry_impact_cost,
                "exit_impact_cost_sol": exit_impact_cost,
                "modeled_total_execution_cost_sol": (
                    entry_fee + exit_fee + entry_impact_cost + exit_impact_cost + overlay
                ),
            }
        )
    else:
        row.update(
            {
                "return_pct": None,
                "gross_return": None,
                "pnl_sol": None,
                "fee_cost_sol": (
                    float(entry.get("quote_fee") or 0.0) if entry_filled else 0.0
                ),
                "overlay_fee_cost_sol": 0.0,
                "entry_impact_cost_sol": None,
                "exit_impact_cost_sol": None,
                "modeled_total_execution_cost_sol": None,
            }
        )
    return row


def simulate_scenario_rows(
    decisions: Sequence[Decision],
    scenario: Scenario,
    loaded: LoadedCorpus,
    config: ResearchConfig,
) -> list[dict[str, Any]]:
    if scenario.execution_model == "print_mark":
        return simulate_print_mark_rows(decisions, config, scenario)
    if scenario.execution_model != "direct_pool":
        raise ValueError(f"unknown execution model: {scenario.execution_model}")
    return [
        simulate_direct_trade(decision, scenario, loaded, config)
        for decision in decisions
    ]


__all__ = [
    "PROVENANCE_PRINT",
    "PROVENANCE_DIRECT",
    "PROVENANCE_LATENCY",
    "PROVENANCE_BUNDLE",
    "LoadedCorpus",
    "load_corpus_and_replay",
    "simulate_print_mark_rows",
    "simulate_direct_trade",
    "simulate_scenario_rows",
    "InMemoryExecutionSimulator",
    "fill_summary",
]
