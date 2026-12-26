"""Configuration and provenance labels for the isolated historical research.

This package is strictly research-only. It never imports or writes any paper
lane state, wallet code, signing code or live execution path.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

from stream_migrate_lane import WSOL_MINT

REPLAY_BASE_URL = "https://replay.pumpapi.io"

ENTRY_DELAYS_MS: tuple[int, ...] = (0, 100, 250, 500, 750, 1000, 1500, 2000)
EXIT_DELAYS_MS: tuple[int, ...] = (0, 100, 250, 500, 750, 1000, 1500)
HOLDING_PERIODS_MS: tuple[int, ...] = (15_000, 20_000, 30_000, 45_000, 60_000)

# Consistent human-readable labels written into every artifact.
PROVENANCE_LABELS: dict[str, str] = {
    "feed_print_marks": (
        "measured PumpAPI archive print prices (selected pool, point-in-time); "
        "not Jupiter execution"
    ),
    "direct_pool_fills": (
        "reconstructed/modeled constant-product fills from archival pool reserves "
        "using the project ExecutionSimulator/direct quote formulas; NOT actual "
        "historical Jupiter fills"
    ),
    "baseline_flat_fee": (
        "modeled 1.25% per side flat fee used by the frozen paper strategy's "
        "print-mark trade_return convention"
    ),
    "pool_fees": (
        "modeled from the archive event solRouteFeeRate/poolFeeRate fields and "
        "applied by ExecutionSimulator"
    ),
    "price_impact": (
        "modeled constant-product reserve impact reported by the simulator; "
        "aggregate approximation, not instruction-level slippage"
    ),
    "bundle_detection": (
        "heuristic suspected Jito bundle clustering of same-mint transactions "
        "within a configurable millisecond window; not proof of a bundle"
    ),
    "latency": (
        "modeled strategy/feed/execution delay components; not measured wallet "
        "or RPC latency. localTimestamp is preserved for provenance only and is "
        "never treated as bot latency."
    ),
    "balance": (
        "paper research ledger balance in SOL; starting_sol is a display/accounting "
        "starting balance and not live wallet state"
    ),
}


@dataclass(frozen=True, slots=True)
class FrozenStrategyConfig:
    """Frozen zero-delay research baseline contract.

    The strategy is the Pump.fun AMM migration scanner. Timing is anchored to
    the first qualifying BUY decision point, never the migration event.
    """

    rule_id: str = "scanner_pumpfun_amm_migrate_liquidity_v1"
    min_liquidity_sol: float = 30.0
    allowed_pools: frozenset[str] = frozenset({"pump-amm"})
    min_notional_sol: float = 0.01
    min_first_print_sol: float = 0.5
    max_first_print_sol: float = 10.0
    entry_deadline_ms: int = 150
    entry_window_ms: int = 5_000
    freshness_ms: int = 60_000
    horizon_ms: int = 30_000
    max_open: int = 10
    notional_sol: float = 0.2
    fee: float = 0.0125
    starting_sol: float = 10.0
    quote_mint: str = WSOL_MINT

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["allowed_pools"] = sorted(self.allowed_pools)
        return payload

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "FrozenStrategyConfig":
        values = dict(payload)
        values["allowed_pools"] = frozenset(values.get("allowed_pools") or [])
        return cls(**values)


@dataclass(frozen=True, slots=True)
class LatencyConfig:
    """Separate modeled delay components.

    Total delay is the arithmetic sum of strategy, feed and execution latency.
    No component is derived from localTimestamp and no component is counted
    twice.
    """

    entry_feed_latency_ms: int = 0
    entry_execution_latency_ms: int = 0
    exit_feed_latency_ms: int = 0
    exit_execution_latency_ms: int = 0

    def entry_total_ms(self, strategy_delay_ms: int) -> int:
        return int(strategy_delay_ms) + int(self.entry_feed_latency_ms) + int(
            self.entry_execution_latency_ms
        )

    def exit_total_ms(self, strategy_delay_ms: int) -> int:
        return int(strategy_delay_ms) + int(self.exit_feed_latency_ms) + int(
            self.exit_execution_latency_ms
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class BundleConfig:
    """Configurable same-token transaction clustering heuristic."""

    enabled: bool = True
    window_ms: int = 3
    min_transactions: int = 2
    max_span_ms: int = 50
    require_same_block: bool = True
    avoid_insertion: bool = True
    label: str = "suspected_bundle_heuristic"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class SplitsConfig:
    """Chronological day-based train/validation/test split.

    When fewer than three calendar days are present, the dates are grouped by
    chronological unique timestamp quantiles instead. Selection uses only the
    validation split; the test split is never used to pick parameters.

    Selection coverage constraints prevent a candidate from winning by
    selectively dropping baseline entries or leaving filled entries unexited:
    ``min_entry_coverage`` is the fraction of baseline validation entries the
    candidate must also enter, and ``min_exit_coverage`` is the fraction of the
    candidate's filled validation entries that must have a filled exit.
    """

    train_fraction: float = 0.6
    validation_fraction: float = 0.2
    selection_split: str = "validation"
    min_selection_trades: int = 20
    min_entry_coverage: float = 0.95
    min_exit_coverage: float = 0.95

    def __post_init__(self) -> None:
        if self.min_selection_trades < 0:
            raise ValueError("min_selection_trades must be non-negative")
        for name in ("min_entry_coverage", "min_exit_coverage"):
            value = float(getattr(self, name))
            if not (0.0 <= value <= 1.0):
                raise ValueError(f"{name} must be between 0 and 1")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class ResearchConfig:
    replay_root: Path = Path("/mnt/HDD/PumpAPI_Replay_Zst")
    days: tuple[str, ...] = ()
    hours: tuple[int, ...] = tuple(range(24))
    workers: int = 1
    strict_json_scan: bool = False
    allow_missing_hours: bool = False
    allow_corrupt_hours: bool = False
    reuse_cache: bool = True
    checksum_archives: bool = True
    strategy: FrozenStrategyConfig = field(default_factory=FrozenStrategyConfig)
    latency: LatencyConfig = field(default_factory=LatencyConfig)
    bundle: BundleConfig = field(default_factory=BundleConfig)
    splits: SplitsConfig = field(default_factory=SplitsConfig)
    entry_delays_ms: tuple[int, ...] = ENTRY_DELAYS_MS
    exit_delays_ms: tuple[int, ...] = EXIT_DELAYS_MS
    holding_periods_ms: tuple[int, ...] = HOLDING_PERIODS_MS
    bootstrap_resamples: int = 500
    bootstrap_seed: int = 20261226
    block_bootstrap_block_size: int = 5
    equity_curve_max_rows: int = 500_000
    adverse_case_limit: int = 100
    run_dir: Path | None = None
    cache_dir_name: str = "filtered_cache"
    dedupe_window_ms: int = 300_000
    collection_margin_ms: int = 2_000
    max_state_age_ms: int | None = 60_000
    remote_base_url: str = REPLAY_BASE_URL
    remote_retries: int = 4
    remote_backoff_s: float = 1.0
    remote_timeout_s: float = 60.0

    @property
    def max_entry_delay_ms(self) -> int:
        return max(int(x) for x in self.entry_delays_ms) + int(
            self.latency.entry_feed_latency_ms
        ) + int(self.latency.entry_execution_latency_ms)

    @property
    def max_exit_delay_ms(self) -> int:
        return max(int(x) for x in self.exit_delays_ms) + int(
            self.latency.exit_feed_latency_ms
        ) + int(self.latency.exit_execution_latency_ms)

    @property
    def max_hold_ms(self) -> int:
        return max(int(x) for x in self.holding_periods_ms)

    def collection_window_ms(self) -> int:
        bundle_span = (
            int(self.bundle.max_span_ms) + int(self.bundle.window_ms)
            if self.bundle.enabled
            else 0
        )
        return (
            int(self.strategy.entry_deadline_ms)
            + self.max_entry_delay_ms
            + self.max_hold_ms
            + self.max_exit_delay_ms
            + bundle_span
            + int(self.collection_margin_ms)
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "replay_root": str(self.replay_root),
            "days": list(self.days),
            "hours": list(self.hours),
            "workers": self.workers,
            "strict_json_scan": self.strict_json_scan,
            "allow_missing_hours": self.allow_missing_hours,
            "allow_corrupt_hours": self.allow_corrupt_hours,
            "reuse_cache": self.reuse_cache,
            "checksum_archives": self.checksum_archives,
            "strategy": self.strategy.to_dict(),
            "latency": self.latency.to_dict(),
            "bundle": self.bundle.to_dict(),
            "splits": self.splits.to_dict(),
            "entry_delays_ms": list(self.entry_delays_ms),
            "exit_delays_ms": list(self.exit_delays_ms),
            "holding_periods_ms": list(self.holding_periods_ms),
            "bootstrap_resamples": self.bootstrap_resamples,
            "bootstrap_seed": self.bootstrap_seed,
            "block_bootstrap_block_size": self.block_bootstrap_block_size,
            "equity_curve_max_rows": self.equity_curve_max_rows,
            "adverse_case_limit": self.adverse_case_limit,
            "dedupe_window_ms": self.dedupe_window_ms,
            "collection_margin_ms": self.collection_margin_ms,
            "max_state_age_ms": self.max_state_age_ms,
            "remote_base_url": self.remote_base_url,
            "remote_retries": self.remote_retries,
            "remote_backoff_s": self.remote_backoff_s,
            "remote_timeout_s": self.remote_timeout_s,
            "collection_window_ms": self.collection_window_ms(),
            "provenance_labels": dict(PROVENANCE_LABELS),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "ResearchConfig":
        """Rebuild a config from a saved ``config.json`` payload.

        Unknown derived keys (``collection_window_ms``, ``provenance_labels``)
        in older payloads are ignored so report rebuilds stay forward-compatible.
        """
        known = {item.name for item in fields(cls)}
        values: dict[str, Any] = {
            key: value for key, value in payload.items() if key in known
        }
        if "strategy" in values and isinstance(values["strategy"], dict):
            values["strategy"] = FrozenStrategyConfig.from_dict(values["strategy"])
        if "latency" in values and isinstance(values["latency"], dict):
            values["latency"] = LatencyConfig(**values["latency"])
        if "bundle" in values and isinstance(values["bundle"], dict):
            values["bundle"] = BundleConfig(**values["bundle"])
        if "splits" in values and isinstance(values["splits"], dict):
            values["splits"] = SplitsConfig(**values["splits"])
        for key in ("replay_root", "run_dir"):
            if key in values and values[key] is not None:
                values[key] = Path(values[key])
        for key in (
            "days",
            "hours",
            "entry_delays_ms",
            "exit_delays_ms",
            "holding_periods_ms",
        ):
            if key in values and values[key] is not None:
                values[key] = tuple(int(v) if key != "days" else str(v) for v in values[key])
        return cls(**values)

    def write(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
