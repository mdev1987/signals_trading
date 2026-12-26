"""Validation-only scenario selection for the phased optimizer.

Selection contract:

* Only the chronological validation split is read.
* The test split is never inspected during selection.
* Every candidate is compared with the zero-delay direct-pool baseline on one
  fixed validation decision set: the baseline's chronological validation
  decision keys. Ranking and eligibility never use a candidate-specific
  closed-trade subset.
* A filled entry with a failed/missing exit is conservatively valued at
  ``-notional_sol`` (total position loss); an unfilled or missing entry has
  value ``0.0`` (no position taken).
* A candidate is eligible only when the fixed validation decision set and the
  candidate's closed count reach ``min_selection_trades``, candidate entry
  coverage retains at least ``min_entry_coverage`` of baseline entries, and
  candidate exit coverage closes at least ``min_exit_coverage`` of its own
  filled entries.
* Rank by paired validation delta mean (candidate minus zero-delay baseline)
  on the fixed set, then paired delta total, conservative candidate PnL,
  fewer failed exits, higher exit coverage, higher entry coverage, more
  better trades, then scenario name.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .config import ResearchConfig
from .metrics import (
    FAILED_EXIT_SELECTION_POLICY,
    SplitAssigner,
    compute_fixed_set_selection_metrics,
    validation_decision_keys,
)
from .scenarios import Scenario


def _selection_rank(item: dict[str, Any]) -> tuple[Any, ...]:
    return (
        -float(item["selection_delta_mean_sol"]),
        -float(item["selection_delta_total_sol"]),
        -float(item["selection_candidate_pnl_sol"]),
        int(item["selection_candidate_failed_exit_count"]),
        -float(item["selection_exit_coverage"]),
        -float(item["selection_entry_coverage"]),
        -int(item["selection_better_trades"]),
        str(item["scenario"]),
    )


def select_scenario(
    stage: str,
    scenarios: Sequence[Scenario],
    metrics_by_name: dict[str, dict[str, Any]],
    config: ResearchConfig,
    *,
    rows_by_name: Mapping[str, Sequence[dict[str, Any]]],
    split_assigner: SplitAssigner,
    reference_name: str = "direct_zero_delay_h30s",
) -> dict[str, Any]:
    """Select one scenario on the validation split only."""
    selection_split = str(config.splits.selection_split)
    if selection_split != "validation":
        raise ValueError(
            "parameter selection is only permitted on the validation split; "
            f"got selection_split={selection_split!r}"
        )
    if reference_name not in rows_by_name:
        raise ValueError(
            f"selection reference scenario {reference_name!r} has no trade rows"
        )
    min_trades = int(config.splits.min_selection_trades)
    min_entry_coverage = float(config.splits.min_entry_coverage)
    min_exit_coverage = float(config.splits.min_exit_coverage)

    reference_rows = rows_by_name[reference_name]
    fixed_keys = validation_decision_keys(
        reference_rows,
        split_assigner,
        split=selection_split,
    )

    candidates: list[dict[str, Any]] = []
    eligible: list[dict[str, Any]] = []
    for scenario in scenarios:
        metrics = metrics_by_name[scenario.name]
        validation = metrics["breakdowns"]["by_split"]["validation"]
        n = int(validation.get("n") or 0)
        mean_pnl = validation.get("mean_pnl_sol")
        rows = rows_by_name.get(scenario.name, [])
        selection = compute_fixed_set_selection_metrics(
            rows,
            reference_rows,
            scenario_name=scenario.name,
            reference_name=reference_name,
            config=config,
            split_assigner=split_assigner,
            fixed_keys=fixed_keys,
            split=selection_split,
        )
        reasons: list[str] = []
        if selection["fixed_validation_decisions"] < min_trades:
            reasons.append(
                f"fixed_validation_decisions={selection['fixed_validation_decisions']} "
                f"< min_selection_trades={min_trades}"
            )
        if selection["candidate_validation_closed_count"] < min_trades:
            reasons.append(
                "candidate_closed="
                f"{selection['candidate_validation_closed_count']} "
                f"< min_selection_trades={min_trades}"
            )
        if float(selection["entry_coverage"]) < min_entry_coverage:
            reasons.append(
                f"entry_coverage={selection['entry_coverage']:.6f} "
                f"< min_entry_coverage={min_entry_coverage:.6f}"
            )
        if float(selection["exit_coverage"]) < min_exit_coverage:
            reasons.append(
                f"exit_coverage={selection['exit_coverage']:.6f} "
                f"< min_exit_coverage={min_exit_coverage:.6f}"
            )
        if selection["delta_mean_conservative_sol"] is None:
            reasons.append("paired validation delta is undefined")
        is_eligible = not reasons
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
            "validation_decision_count": selection["fixed_validation_decisions"],
            "selection_candidate_closed_count": selection[
                "candidate_validation_closed_count"
            ],
            "selection_candidate_entry_count": selection[
                "candidate_validation_entry_count"
            ],
            "selection_candidate_exit_filled_count": selection[
                "candidate_validation_exit_filled_count"
            ],
            "selection_candidate_failed_exit_count": selection[
                "candidate_validation_failed_exit_count"
            ],
            "selection_candidate_no_entry_count": selection[
                "candidate_validation_no_entry_count"
            ],
            "selection_reference_entry_count": selection[
                "reference_validation_entry_count"
            ],
            "selection_entry_coverage": selection["entry_coverage"],
            "selection_exit_coverage": selection["exit_coverage"],
            "selection_candidate_pnl_sol": selection[
                "candidate_pnl_conservative_sol"
            ],
            "selection_reference_pnl_sol": selection[
                "reference_pnl_conservative_sol"
            ],
            "selection_delta_total_sol": selection[
                "delta_total_conservative_sol"
            ],
            "selection_delta_mean_sol": selection[
                "delta_mean_conservative_sol"
            ],
            "selection_better_trades": selection["better_trades"],
            "selection_worse_trades": selection["worse_trades"],
            "selection_tied_trades": selection["tied_trades"],
            "selection_metrics": selection,
            "eligibility_reasons": reasons,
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
            f"Highest paired validation mean delta versus {reference_name} on "
            f"the fixed validation decision set ({len(fixed_keys)} decisions) "
            f"among {len(eligible)} eligible candidate(s); required "
            f">= {min_trades} fixed decisions and closed trades, entry coverage "
            f">= {min_entry_coverage:.2f}, exit coverage >= "
            f"{min_exit_coverage:.2f}."
        )
    else:
        reason = (
            f"No candidate met the fixed-set selection constraints "
            f"(fixed decisions and closed trades >= {min_trades}, entry "
            f"coverage >= {min_entry_coverage:.2f}, exit coverage >= "
            f"{min_exit_coverage:.2f}); no parameter selected for this stage."
        )
    return {
        "stage": stage,
        "selection_split_used": "validation",
        "test_used_for_selection": False,
        "selection_split_configured": selection_split,
        "selection_reference_scenario": reference_name,
        "fixed_validation_decision_count": len(fixed_keys),
        "failed_exit_policy": FAILED_EXIT_SELECTION_POLICY,
        "failed_exit_loss_sol": -float(config.strategy.notional_sol),
        "min_selection_trades": min_trades,
        "min_entry_coverage": min_entry_coverage,
        "min_exit_coverage": min_exit_coverage,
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
