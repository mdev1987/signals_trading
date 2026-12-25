"""Isolated historical replay / delay-optimizer pipeline.

Stages (all read-only research; no live or paper strategy files are touched):

1. Ingest hourly PumpAPI replay archives into verified raw-line filtered caches.
2. Stream candidate events once: normalize, replay frozen strategy for all
   holding periods, collect per-pool snapshots and transaction timelines.
3. Run zero-delay strategy parity against ``v9_stop_study.replay``.
4. Evaluate frozen print-mark and direct-pool zero-delay baselines.
5. Only when parity passes: independent entry sweep, exit sweep, holding-period
   sweep, then the combined matrix at the validation-selected holding period.
6. Write metrics, common-subset comparisons, equity curves, breakdowns, adverse
   cases, rejected executions, optimization selection, summary and manifest.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import ResearchConfig
from .engine import (
    LoadedCorpus,
    load_corpus_and_replay,
    simulate_scenario_rows,
)
from .ingest import CorpusIngestError, ingest_corpus
from .metrics import (
    SplitAssigner,
    build_split_assigner,
    compute_adverse_cases,
    compute_common_subset,
    compute_scenario_metrics,
    rejection_examples,
)
from .optimize import (
    select_scenario,
    selected_hold_ms_from_stage,
    skipped_stage,
)
from .parity import run_strategy_parity
from .report import (
    breakdown_rows,
    build_optimization_payload,
    build_output_manifest,
    common_subset_rows,
    scenario_metrics_rows,
    utc_now_iso,
    write_csv,
    write_json,
    write_jsonl,
    write_markdown_summary,
)
from .scenarios import (
    Scenario,
    baseline_scenarios,
    combined_matrix_scenarios,
    dedupe_scenarios,
    entry_sweep_scenarios,
    exit_sweep_scenarios,
    hold_sweep_scenarios,
)


def default_run_dir(
    config: ResearchConfig,
    output_root: Path,
    *,
    run_name: str | None = None,
) -> Path:
    if config.run_dir is not None:
        return Path(config.run_dir)
    if run_name:
        return Path(output_root) / run_name
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    if config.days:
        day_label = (
            config.days[0]
            if len(config.days) == 1
            else f"{config.days[0]}_{config.days[-1]}"
        )
    else:
        day_label = "nodays"
    hours_label = (
        "allhours"
        if tuple(config.hours) == tuple(range(24))
        else "h" + "-".join(str(int(h)) for h in config.hours[:2])
    )
    return Path(output_root) / f"run_{stamp}_{day_label}_{hours_label}"


def _scenario_meta_row(scenario: Scenario) -> dict[str, Any]:
    return {
        "scenario": scenario.name,
        "execution_model": scenario.execution_model,
        "stage": scenario.stage,
        "entry_delay_ms": int(scenario.entry_strategy_delay_ms),
        "exit_delay_ms": int(scenario.exit_strategy_delay_ms),
        "hold_ms": int(scenario.hold_ms),
    }


def run_research(
    config: ResearchConfig,
    *,
    output_root: Path = Path("output/historical_optimizer"),
    run_name: str | None = None,
) -> dict[str, Any]:
    started = time.time()
    started_at = utc_now_iso()
    run_dir = default_run_dir(config, output_root, run_name=run_name)
    run_dir.mkdir(parents=True, exist_ok=True)

    config_payload = config.to_dict()
    config_payload["run_dir"] = str(run_dir)
    write_json(run_dir / "config.json", config_payload)

    ingest = ingest_corpus(config, run_dir)
    archive_manifest = ingest["archive_manifest"]
    filtered_manifest = ingest["filtered_manifest"]
    cache_files: list[Path] = list(ingest["cache_files"])
    if not cache_files:
        raise CorpusIngestError(
            "no filtered cache files were produced; check replay_root, days and hours"
        )

    horizon_ms = int(config.strategy.horizon_ms)
    hold_periods = sorted(
        {int(h) for h in config.holding_periods_ms} | {horizon_ms}
    )
    loaded: LoadedCorpus = load_corpus_and_replay(
        cache_files,
        config,
        hold_periods,
        normalized_path=run_dir / "normalized_events.jsonl.zst",
    )
    if loaded.normalized_output is not None:
        write_json(
            run_dir / "normalized_events_manifest.json",
            loaded.normalized_output,
        )

    strategy_replay_summary = {
        "schema": "historical_research_strategy_replay_v1",
        "rule_id": config.strategy.rule_id,
        "raw_events_seen": loaded.raw_events_seen,
        "replays": {
            str(hold): {
                **replay.to_dict(),
                "decisions": len(replay.decisions),
            }
            for hold, replay in sorted(loaded.replays_by_hold.items())
        },
    }
    write_json(run_dir / "strategy_replay.json", strategy_replay_summary)

    parity = run_strategy_parity(cache_files, config, loaded, hold_ms=horizon_ms)
    write_json(run_dir / "parity.json", parity)

    reference_decisions = loaded.replays_by_hold[horizon_ms].decisions
    split_assigner: SplitAssigner = build_split_assigner(
        reference_decisions, config
    )
    split_info = split_assigner.to_dict()
    write_json(
        run_dir / "split_manifest.json",
        {"schema": "historical_research_split_v1", **split_info},
    )

    metrics_by_name: dict[str, dict[str, Any]] = {}
    rows_by_name: dict[str, list[dict[str, Any]]] = {}
    scenario_defs: dict[str, dict[str, Any]] = {}
    scenario_order: list[str] = []

    def evaluate(scenario: Scenario) -> dict[str, Any]:
        if scenario.name in metrics_by_name:
            return metrics_by_name[scenario.name]
        replay = loaded.replays_by_hold.get(int(scenario.hold_ms))
        if replay is None:
            raise ValueError(
                f"scenario {scenario.name} requires replay hold {scenario.hold_ms}ms"
            )
        rows = simulate_scenario_rows(replay.decisions, scenario, loaded, config)
        metrics = compute_scenario_metrics(rows, config, split_assigner)
        metrics["scenario"] = scenario.to_dict()
        metrics["stage"] = scenario.stage
        metrics_by_name[scenario.name] = metrics
        rows_by_name[scenario.name] = rows
        scenario_defs[scenario.name] = scenario.to_dict()
        scenario_order.append(scenario.name)
        return metrics

    baselines = dedupe_scenarios(baseline_scenarios(config))
    for scenario in baselines:
        evaluate(scenario)
    baseline_names = [scenario.name for scenario in baselines]
    reference_name = "direct_zero_delay_h30s"

    parity_passed = bool(parity.get("passed"))
    stages: dict[str, dict[str, Any]] = {}
    combined_hold_ms = horizon_ms
    combined_hold_source = "frozen_horizon"

    if parity_passed:
        entry_scenarios = dedupe_scenarios(entry_sweep_scenarios(config))
        for scenario in entry_scenarios:
            evaluate(scenario)
        entry_result = select_scenario(
            "entry_sweep", entry_scenarios, metrics_by_name, config
        )
        entry_result["ran"] = True
        stages["entry_sweep"] = entry_result

        exit_scenarios = dedupe_scenarios(exit_sweep_scenarios(config))
        for scenario in exit_scenarios:
            evaluate(scenario)
        exit_result = select_scenario(
            "exit_sweep", exit_scenarios, metrics_by_name, config
        )
        exit_result["ran"] = True
        stages["exit_sweep"] = exit_result

        hold_scenarios = dedupe_scenarios(hold_sweep_scenarios(config))
        for scenario in hold_scenarios:
            evaluate(scenario)
        hold_result = select_scenario(
            "hold_sweep", hold_scenarios, metrics_by_name, config
        )
        hold_result["ran"] = True
        stages["hold_sweep"] = hold_result

        combined_hold_ms = selected_hold_ms_from_stage(hold_result, config)
        combined_hold_source = (
            "validation_selected_hold_sweep"
            if hold_result.get("selected")
            else "frozen_horizon_fallback_no_eligible_hold"
        )
        matrix_scenarios = dedupe_scenarios(
            combined_matrix_scenarios(config, hold_ms=combined_hold_ms)
        )
        for scenario in matrix_scenarios:
            evaluate(scenario)
        matrix_result = select_scenario(
            "combined_matrix", matrix_scenarios, metrics_by_name, config
        )
        matrix_result["ran"] = True
        matrix_result["hold_ms"] = combined_hold_ms
        matrix_result["hold_source"] = combined_hold_source
        stages["combined_matrix"] = matrix_result
    else:
        for stage in ("entry_sweep", "exit_sweep", "hold_sweep", "combined_matrix"):
            stages[stage] = skipped_stage(
                stage, "zero_delay_parity_failed"
            )

    # Common-trade-subset and severe adverse-selection analyses vs the direct
    # zero-delay baseline. These are descriptive and never used for selection.
    reference_rows = rows_by_name[reference_name]
    common_by_name: dict[str, dict[str, Any]] = {}
    adverse_all: list[dict[str, Any]] = []
    direct_scenario_names: set[str] = set()
    for name in scenario_order:
        scenario_meta = scenario_defs[name]
        if scenario_meta.get("execution_model") == "direct_pool":
            direct_scenario_names.add(name)
        common_by_name[name] = compute_common_subset(
            rows_by_name[name],
            reference_rows,
            scenario_name=name,
            reference_name=reference_name,
        )
        cases = compute_adverse_cases(
            rows_by_name[name],
            reference_rows,
            limit=int(config.adverse_case_limit),
            reference_name=reference_name,
        )
        for case in cases:
            case["scenario"] = name
            adverse_all.append(case)
    adverse_all.sort(
        key=lambda case: (
            float(case.get("delta_pnl_sol") or 0.0),
            str(case.get("scenario") or ""),
            str(case.get("decision_key") or ""),
        )
    )

    rejected_executions = {
        "schema": "historical_research_rejected_executions_v1",
        "provenance": "modeled_direct_pool_or_print_mark_rejections_are_not_live_orders",
        "examples_per_scenario": 20,
        "strategy_replay_summary": strategy_replay_summary,
        "scenarios": {
            name: {
                "counts": metrics_by_name[name]["counts"],
                "examples": rejection_examples(
                    rows_by_name[name], limit=20
                ),
            }
            for name in scenario_order
        },
    }

    metrics_for_json = {
        name: {
            key: value
            for key, value in metrics_by_name[name].items()
            if key != "equity_curve"
        }
        for name in scenario_order
    }
    write_json(
        run_dir / "scenario_definitions.json",
        {
            "schema": "historical_research_scenario_definitions_v1",
            "order": list(scenario_order),
            "baseline_reference_scenario": reference_name,
            "scenarios": scenario_defs,
        },
    )
    write_json(
        run_dir / "scenario_metrics.json",
        {
            "schema": "historical_research_scenario_metrics_v1",
            "provenance_labels": config_payload.get("provenance_labels"),
            "scenarios": metrics_for_json,
        },
    )
    metrics_rows = scenario_metrics_rows(scenario_order, metrics_by_name)
    write_csv(run_dir / "scenario_metrics.csv", metrics_rows)
    write_json(
        run_dir / "common_subset.json",
        {
            "schema": "historical_research_common_subset_v1",
            "reference_scenario": reference_name,
            "note": (
                "Common closed decision-key intersection versus the zero-delay "
                "direct-pool baseline; scenario-only and reference-only closed "
                "trades are excluded from the common metrics and counted."
            ),
            "scenarios": common_by_name,
        },
    )
    write_csv(
        run_dir / "common_subset.csv",
        common_subset_rows(scenario_order, common_by_name),
    )
    write_csv(
        run_dir / "breakdowns.csv",
        breakdown_rows(scenario_order, metrics_by_name),
    )
    write_jsonl(
        run_dir / "trades.jsonl",
        (
            row
            for name in scenario_order
            for row in rows_by_name[name]
        ),
    )
    equity_rows: list[dict[str, Any]] = []
    for name in scenario_order:
        for point in metrics_by_name[name].get("equity_curve", []):
            equity_rows.append({"scenario": name, **point})
    write_csv(
        run_dir / "equity_curves.csv",
        equity_rows,
        fieldnames=[
            "scenario",
            "trade_index",
            "exit_ts",
            "pnl_sol",
            "balance_sol",
            "peak_sol",
            "drawdown_sol",
            "drawdown_pct",
        ],
    )
    write_json(run_dir / "rejected_executions.json", rejected_executions)
    write_json(
        run_dir / "adverse_selection_cases.json",
        {
            "schema": "historical_research_adverse_selection_v1",
            "reference_scenario": reference_name,
            "provenance": (
                "common-trade PnL deterioration of modeled scenarios versus the "
                "modeled zero-delay direct-pool baseline"
            ),
            "limit_per_scenario": int(config.adverse_case_limit),
            "cases": adverse_all,
        },
    )
    write_csv(
        run_dir / "adverse_selection_cases.csv",
        adverse_all,
        fieldnames=[
            "scenario",
            "reference_scenario",
            "stage",
            "decision_key",
            "mint",
            "pool",
            "decision_ts",
            "decision_delay_ms",
            "base_entry_fill_ts",
            "scenario_entry_fill_ts",
            "entry_fill_delta_ms",
            "base_entry_px",
            "scenario_entry_px",
            "entry_price_change_pct",
            "base_exit_fill_ts",
            "scenario_exit_fill_ts",
            "base_pnl_sol",
            "scenario_pnl_sol",
            "delta_pnl_sol",
            "base_return_pct",
            "scenario_return_pct",
            "entry_bundle_deferral_ms",
            "exit_bundle_deferral_ms",
            "scenario_entry_status",
            "scenario_exit_status",
        ],
    )

    optimization = build_optimization_payload(
        parity=parity,
        split_assigner=split_info,
        stages=stages,
    )
    optimization["combined_matrix_hold_ms"] = combined_hold_ms
    optimization["combined_matrix_hold_source"] = combined_hold_source
    optimization["baseline_scenarios"] = baseline_names
    optimization["reference_scenario"] = reference_name
    matrix_stage = stages.get("combined_matrix") or {}
    matrix_selected = matrix_stage.get("selected")
    if parity_passed and matrix_selected:
        optimization["final_selected"] = {
            "stage": "combined_matrix",
            "scenario": matrix_selected["scenario"],
            "basis": (
                "validation-selected entry and exit delay at the "
                "validation-selected holding period; chronological test split "
                "untouched during selection"
            ),
            "selected_on": "validation",
            "test_used_for_selection": False,
            "hold_ms": combined_hold_ms,
            "hold_source": combined_hold_source,
        }
    elif parity_passed:
        optimization["final_selected"] = {
            "stage": "combined_matrix",
            "scenario": None,
            "basis": (
                "no combined-matrix candidate met min_selection_trades on the "
                "validation split"
            ),
            "selected_on": "validation",
            "test_used_for_selection": False,
            "hold_ms": combined_hold_ms,
            "hold_source": combined_hold_source,
        }
    else:
        optimization["final_selected"] = {
            "stage": None,
            "scenario": None,
            "basis": "zero-delay parity gate failed; optimization skipped",
            "selected_on": None,
            "test_used_for_selection": False,
        }
    write_json(run_dir / "optimization.json", optimization)

    elapsed_s = time.time() - started
    direct_adverse = [
        case for case in adverse_all if case.get("scenario") in direct_scenario_names
    ]
    final_selected_name = (optimization.get("final_selected") or {}).get("scenario")
    report_adverse = direct_adverse
    if final_selected_name:
        focus = [c for c in direct_adverse if c.get("scenario") == final_selected_name]
        if focus:
            report_adverse = focus
    write_markdown_summary(
        run_dir / "summary.md",
        config_payload=config_payload,
        archive_manifest=archive_manifest,
        filtered_manifest=filtered_manifest,
        normalization_manifest=loaded.normalized_output,
        parity=parity,
        scenario_order=scenario_order,
        scenario_meta=scenario_defs,
        metrics_by_name=metrics_by_name,
        common_by_name=common_by_name,
        optimization=optimization,
        adverse_cases=report_adverse[:20],
        rejected_executions=rejected_executions,
        run_dir=run_dir,
        elapsed_s=elapsed_s,
    )

    manifest = build_output_manifest(
        run_dir,
        config_path=run_dir / "config.json",
        started_at=started_at,
        extra={
            "schema": "historical_research_run_metadata_v1",
            "elapsed_s": round(elapsed_s, 3),
            "parity_passed": parity_passed,
            "scenario_count": len(scenario_order),
            "baseline_scenarios": baseline_names,
            "reference_scenario": reference_name,
            "final_selected_scenario": final_selected_name,
            "decision_anchor": "first_qualifying_buy_print_not_migration",
            "read_only_research": True,
        },
    )
    return {
        "run_dir": str(run_dir),
        "parity_passed": parity_passed,
        "parity": parity,
        "optimization": optimization,
        "scenario_order": scenario_order,
        "metrics_by_name": metrics_by_name,
        "common_by_name": common_by_name,
        "adverse_cases": adverse_all,
        "elapsed_s": elapsed_s,
        "manifest": manifest,
    }


__all__ = ["default_run_dir", "run_research"]
