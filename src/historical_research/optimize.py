"""Validation-only scenario selection for the phased optimizer.

Selection contract:

* Only the chronological validation split is read.
* The test split is never inspected during selection.
* A candidate must have at least ``min_selection_trades`` closed validation
  trades.
* Rank by validation mean PnL per closed trade, then validation total PnL,
  validation median return, validation profit factor, then scenario name.
"""

from __future__ import annotations

from typing import Any, Sequence

from .config import ResearchConfig
from .scenarios import Scenario


def _pf_score(value: Any) -> float:
    if value is None:
        return float("-inf")
    try:
        return float(value)
    except (TypeError, ValueError):
        return float("-inf")


def _selection_rank(item: dict[str, Any]) -> tuple[Any, ...]:
    return (
        -float(item["validation_mean_pnl_sol"]),
        -float(item["validation_pnl_sol"]),
        -float(item["validation_median_return"]),
        -_pf_score(item["validation_profit_factor"]),
        str(item["scenario"]),
    )


def select_scenario(
    stage: str,
    scenarios: Sequence[Scenario],
    metrics_by_name: dict[str, dict[str, Any]],
    config: ResearchConfig,
) -> dict[str, Any]:
    """Select one scenario on the validation split only."""
    selection_split = str(config.splits.selection_split)
    if selection_split != "validation":
        raise ValueError(
            "parameter selection is only permitted on the validation split; "
            f"got selection_split={selection_split!r}"
        )
    min_trades = int(config.splits.min_selection_trades)
    candidates: list[dict[str, Any]] = []
    eligible: list[dict[str, Any]] = []
    for scenario in scenarios:
        metrics = metrics_by_name[scenario.name]
        validation = metrics["breakdowns"]["by_split"]["validation"]
        n = int(validation.get("n") or 0)
        mean_pnl = validation.get("mean_pnl_sol")
        is_eligible = n >= min_trades and mean_pnl is not None
        item: dict[str, Any] = {
            "scenario": scenario.name,
            "stage": stage,
            "execution_model": scenario.execution_model,
            "entry_delay_ms": int(scenario.entry_strategy_delay_ms),
            "exit_delay_ms": int(scenario.exit_strategy_delay_ms),
            "hold_ms": int(scenario.hold_ms),
            "validation_n": n,
            "validation_pnl_sol": validation.get("pnl_sol"),
            "validation_mean_pnl_sol": mean_pnl,
            "validation_median_return": validation.get("median_return"),
            "validation_win_rate": validation.get("win_rate"),
            "validation_profit_factor": validation.get("profit_factor"),
            "eligible": bool(is_eligible),
        }
        candidates.append(item)
        if is_eligible:
            eligible.append(item)

    selected: dict[str, Any] | None = None
    reason: str
    if eligible:
        best = min(eligible, key=_selection_rank)
        selected = {
            **best,
            "selected_on": "validation",
            "selection_split_used": "validation",
            "test_used_for_selection": False,
        }
        reason = (
            f"Highest validation mean PnL among {len(eligible)} eligible "
            f"candidate(s) with >= {min_trades} closed validation trades."
        )
    else:
        reason = (
            f"No candidate reached min_selection_trades={min_trades} closed "
            "validation trades; no parameter selected for this stage."
        )
    return {
        "stage": stage,
        "selection_split_used": "validation",
        "test_used_for_selection": False,
        "selection_split_configured": selection_split,
        "min_selection_trades": min_trades,
        "eligible_count": len(eligible),
        "selected": selected,
        "selection_reason": reason,
        "candidates": candidates,
    }


def selected_hold_ms_from_stage(
    hold_stage: dict[str, Any] | None,
    config: ResearchConfig,
) -> int:
    """Holding period chosen for the combined matrix.

    Uses the validation-selected holding period from the independent hold
    sweep, falling back to the frozen 30 s horizon only when no hold candidate
    met the selection minimum.
    """
    if hold_stage and hold_stage.get("selected"):
        hold = hold_stage["selected"].get("hold_ms")
        if hold is not None:
            return int(hold)
    return int(config.strategy.horizon_ms)


def skipped_stage(stage: str, reason: str) -> dict[str, Any]:
    return {
        "stage": stage,
        "ran": False,
        "skipped_reason": reason,
        "selection_split_used": "validation",
        "test_used_for_selection": False,
        "selected": None,
        "candidates": [],
    }


__all__ = [
    "select_scenario",
    "selected_hold_ms_from_stage",
    "skipped_stage",
]
