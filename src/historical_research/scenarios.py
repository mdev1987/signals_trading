"""Deterministic research scenario definitions."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Iterable

from .config import ResearchConfig


def _clean_ms(value: float) -> str:
    number = float(value) / 1000.0
    if number.is_integer():
        return f"{int(number)}s"
    return f"{number:g}s"


@dataclass(frozen=True, slots=True)
class Scenario:
    name: str
    execution_model: str  # "print_mark" or "direct_pool"
    stage: str
    entry_strategy_delay_ms: int = 0
    exit_strategy_delay_ms: int = 0
    hold_ms: int = 30_000
    entry_feed_latency_ms: int = 0
    entry_execution_latency_ms: int = 0
    exit_feed_latency_ms: int = 0
    exit_execution_latency_ms: int = 0
    bundle_guard: bool = True
    overlay_fee_per_side: float = 0.0

    @property
    def entry_total_latency_ms(self) -> int:
        return (
            self.entry_strategy_delay_ms
            + self.entry_feed_latency_ms
            + self.entry_execution_latency_ms
        )

    @property
    def exit_total_latency_ms(self) -> int:
        return (
            self.exit_strategy_delay_ms
            + self.exit_feed_latency_ms
            + self.exit_execution_latency_ms
        )

    @property
    def key(self) -> tuple[Any, ...]:
        return (
            self.execution_model,
            self.entry_strategy_delay_ms,
            self.exit_strategy_delay_ms,
            self.hold_ms,
            self.entry_feed_latency_ms,
            self.entry_execution_latency_ms,
            self.exit_feed_latency_ms,
            self.exit_execution_latency_ms,
            self.bundle_guard,
            self.overlay_fee_per_side,
        )

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["entry_total_latency_ms"] = self.entry_total_latency_ms
        payload["exit_total_latency_ms"] = self.exit_total_latency_ms
        payload["scenario_key"] = list(self.key)
        payload["provenance"] = (
            "measured_archive_print_mark"
            if self.execution_model == "print_mark"
            else "reconstructed_modeled_direct_pool_fill_not_jupiter"
        )
        return payload

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "Scenario":
        return cls(
            name=str(payload["name"]),
            execution_model=str(payload["execution_model"]),
            stage=str(payload["stage"]),
            entry_strategy_delay_ms=int(payload.get("entry_strategy_delay_ms") or 0),
            exit_strategy_delay_ms=int(payload.get("exit_strategy_delay_ms") or 0),
            hold_ms=int(payload.get("hold_ms") or 0),
            entry_feed_latency_ms=int(payload.get("entry_feed_latency_ms") or 0),
            entry_execution_latency_ms=int(
                payload.get("entry_execution_latency_ms") or 0
            ),
            exit_feed_latency_ms=int(payload.get("exit_feed_latency_ms") or 0),
            exit_execution_latency_ms=int(
                payload.get("exit_execution_latency_ms") or 0
            ),
            bundle_guard=bool(payload.get("bundle_guard", True)),
            overlay_fee_per_side=float(payload.get("overlay_fee_per_side") or 0.0),
        )


def make_scenario(
    config: ResearchConfig,
    *,
    stage: str,
    entry_delay_ms: int,
    exit_delay_ms: int,
    hold_ms: int,
    name: str | None = None,
    execution_model: str = "direct_pool",
    bundle_guard: bool = True,
    overlay_fee_per_side: float = 0.0,
) -> Scenario:
    if execution_model == "print_mark":
        return Scenario(
            name=name or "frozen_print_zero_delay",
            execution_model="print_mark",
            stage=stage,
            entry_strategy_delay_ms=0,
            exit_strategy_delay_ms=0,
            hold_ms=config.strategy.horizon_ms,
            entry_feed_latency_ms=0,
            entry_execution_latency_ms=0,
            exit_feed_latency_ms=0,
            exit_execution_latency_ms=0,
            bundle_guard=False,
            overlay_fee_per_side=0.0,
        )
    latency = config.latency
    return Scenario(
        name=name
        or (
            f"direct_e{entry_delay_ms}_x{exit_delay_ms}_h{_clean_ms(hold_ms)}"
        ),
        execution_model="direct_pool",
        stage=stage,
        entry_strategy_delay_ms=int(entry_delay_ms),
        exit_strategy_delay_ms=int(exit_delay_ms),
        hold_ms=int(hold_ms),
        entry_feed_latency_ms=int(latency.entry_feed_latency_ms),
        entry_execution_latency_ms=int(latency.entry_execution_latency_ms),
        exit_feed_latency_ms=int(latency.exit_feed_latency_ms),
        exit_execution_latency_ms=int(latency.exit_execution_latency_ms),
        bundle_guard=bool(bundle_guard),
        overlay_fee_per_side=float(overlay_fee_per_side),
    )


def baseline_scenarios(config: ResearchConfig) -> list[Scenario]:
    return [
        make_scenario(
            config,
            stage="baseline",
            entry_delay_ms=0,
            exit_delay_ms=0,
            hold_ms=config.strategy.horizon_ms,
            execution_model="print_mark",
            name="frozen_print_zero_delay",
        ),
        make_scenario(
            config,
            stage="baseline",
            entry_delay_ms=0,
            exit_delay_ms=0,
            hold_ms=config.strategy.horizon_ms,
            execution_model="direct_pool",
            name="direct_zero_delay_h30s",
            bundle_guard=True,
        ),
    ]


def entry_sweep_scenarios(config: ResearchConfig) -> list[Scenario]:
    return [
        make_scenario(
            config,
            stage="entry_sweep",
            entry_delay_ms=int(delay),
            exit_delay_ms=0,
            hold_ms=config.strategy.horizon_ms,
            name=f"entry_d{int(delay)}_baseline_exit",
        )
        for delay in config.entry_delays_ms
    ]


def exit_sweep_scenarios(config: ResearchConfig) -> list[Scenario]:
    return [
        make_scenario(
            config,
            stage="exit_sweep",
            entry_delay_ms=0,
            exit_delay_ms=int(delay),
            hold_ms=config.strategy.horizon_ms,
            name=f"exit_d{int(delay)}_baseline_entry",
        )
        for delay in config.exit_delays_ms
    ]


def hold_sweep_scenarios(
    config: ResearchConfig,
    *,
    entry_delay_ms: int = 0,
    exit_delay_ms: int = 0,
) -> list[Scenario]:
    return [
        make_scenario(
            config,
            stage="hold_sweep",
            entry_delay_ms=int(entry_delay_ms),
            exit_delay_ms=int(exit_delay_ms),
            hold_ms=int(hold),
            name=(
                f"hold_{int(hold // 1000)}s_"
                f"e{int(entry_delay_ms)}_x{int(exit_delay_ms)}"
            ),
        )
        for hold in config.holding_periods_ms
    ]


def combined_matrix_scenarios(
    config: ResearchConfig,
    *,
    hold_ms: int | None = None,
) -> list[Scenario]:
    hold = int(hold_ms if hold_ms is not None else config.strategy.horizon_ms)
    hold_label = _clean_ms(hold)
    return [
        make_scenario(
            config,
            stage="combined_matrix",
            entry_delay_ms=int(entry_delay),
            exit_delay_ms=int(exit_delay),
            hold_ms=hold,
            name=(
                f"matrix_e{int(entry_delay)}_x{int(exit_delay)}"
                f"_h{hold_label}"
            ),
        )
        for entry_delay in config.entry_delays_ms
        for exit_delay in config.exit_delays_ms
    ]


def dedupe_scenarios(scenarios: Iterable[Scenario]) -> list[Scenario]:
    seen: set[tuple[Any, ...]] = set()
    result: list[Scenario] = []
    for scenario in scenarios:
        if scenario.key in seen:
            continue
        seen.add(scenario.key)
        result.append(scenario)
    return result


__all__ = [
    "Scenario",
    "make_scenario",
    "baseline_scenarios",
    "entry_sweep_scenarios",
    "exit_sweep_scenarios",
    "hold_sweep_scenarios",
    "combined_matrix_scenarios",
    "dedupe_scenarios",
]
