"""Artifact writers and Markdown summary for historical research runs."""

from __future__ import annotations

import csv
import json
import platform
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

from .ingest import sha256_file
from .metrics import FAILED_EXIT_SELECTION_POLICY


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _json_safe(value: Any) -> Any:
    """Replace non-finite floats so emitted JSON is RFC-compliant."""
    if isinstance(value, float):
        if value != value:
            return "nan"
        if value == float("inf"):
            return "inf"
        if value == float("-inf"):
            return "-inf"
        return value
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            _json_safe(payload), indent=2, sort_keys=True, default=str
        )
        + "\n",
        encoding="utf-8",
    )


def write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(
                json.dumps(
                    _json_safe(row),
                    separators=(",", ":"),
                    sort_keys=True,
                    default=str,
                )
                + "\n"
            )


def write_csv(path: Path, rows: Sequence[dict[str, Any]], fieldnames: Sequence[str] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    columns = list(fieldnames) if fieldnames is not None else []
    if not columns:
        seen: list[str] = []
        for row in rows:
            for key in row:
                if key not in seen:
                    seen.append(key)
        columns = seen
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def _fmt(value: Any, digits: int = 4) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        if value == float("inf"):
            return "inf"
        return f"{value:.{digits}f}"
    return str(value)


def _fmt_ci(ci: Sequence[Any] | None, digits: int = 6) -> str:
    if not ci or len(ci) < 2:
        return "n/a"
    return f"[{float(ci[0]):.{digits}f}, {float(ci[1]):.{digits}f}]"


def _table(headers: Sequence[str], rows: Iterable[Sequence[Any]]) -> str:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(str(cell) for cell in row) + " |")
    return "\n".join(lines)


def _scenario_summary_row(name: str, metrics: dict[str, Any]) -> dict[str, Any]:
    counts = metrics["counts"]
    equity = metrics["equity"]
    costs = metrics["costs"]
    bootstrap = metrics["bootstrap"]
    ci = bootstrap.get("ci95_mean_pnl_sol")
    block_ci = (bootstrap.get("moving_block") or {}).get("ci95_mean_pnl_sol")
    return {
        "scenario": name,
        "closed": metrics["closed"],
        "decisions": counts["decisions_total"],
        "entry_filled": counts["entry_filled"],
        "entry_rejected": counts["entry_rejected_or_missing"],
        "exit_rejected": counts["exit_rejected_or_missing"],
        "unclosed": counts["unclosed"],
        "pnl_sol": metrics["pnl_sol"],
        "mean_pnl_sol": metrics["mean_pnl_sol"],
        "mean_return": metrics["mean_return"],
        "median_return": metrics["median_return"],
        "win_rate": metrics["win_rate"],
        "profit_factor": metrics["profit_factor"],
        "p10_return": metrics["p10_return"],
        "p90_return": metrics["p90_return"],
        "max_drawdown_sol": equity["max_drawdown_sol"],
        "max_drawdown_pct": equity["max_drawdown_pct"],
        "ending_balance_sol": equity["ending_balance_sol"],
        "avg_fee_cost_sol": costs["avg_fee_cost_sol"],
        "avg_impact_cost_sol": costs["avg_impact_cost_sol"],
        "bundle_deferred_entries": counts["bundle_deferred_entries"],
        "bundle_deferred_exits": counts["bundle_deferred_exits"],
        "ci95_low_pnl": ci[0] if ci else None,
        "ci95_high_pnl": ci[1] if ci else None,
        "ci95_low_pnl_moving_block": block_ci[0] if block_ci else None,
        "ci95_high_pnl_moving_block": block_ci[1] if block_ci else None,
        "block_bootstrap_block_size": (
            bootstrap.get("moving_block") or {}
        ).get("block_size"),
    }


def scenario_metrics_rows(scenario_order: Sequence[str], metrics_by_name: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for name in scenario_order:
        metrics = metrics_by_name[name]
        row = _scenario_summary_row(name, metrics)
        row["stage"] = metrics.get("scenario", {}).get("stage")
        row["execution_model"] = metrics.get("scenario", {}).get("execution_model")
        rows.append(row)
    return rows


def common_subset_rows(
    scenario_order: Sequence[str],
    common_by_name: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for name in scenario_order:
        item = common_by_name.get(name)
        if not item:
            continue
        paired = item.get("paired_bootstrap") or {}
        moving_block = paired.get("moving_block") or {}
        paired_ci = paired.get("ci95_mean_delta_sol")
        block_ci = moving_block.get("ci95_mean_delta_sol")
        rows.append(
            {
                "scenario": name,
                "reference": item["reference"],
                "common_closed_trades": item["common_closed_trades"],
                "scenario_only_closed_count": item["scenario_only_closed_count"],
                "reference_only_closed_count": item["reference_only_closed_count"],
                "scenario_pnl_sol_common": item["scenario_common_metrics"]["pnl_sol"],
                "reference_pnl_sol_common": item["reference_common_metrics"]["pnl_sol"],
                "delta_pnl_sol_common": item["delta_pnl_sol"],
                "delta_mean_pnl_sol_common": item["delta_mean_pnl_sol"],
                "mean_return_delta": item["mean_return_delta"],
                "better_trades": item["better_trades"],
                "worse_trades": item["worse_trades"],
                "tied_trades": item["tied_trades"],
                "paired_ci95_mean_delta_low": (
                    paired_ci[0] if paired_ci else None
                ),
                "paired_ci95_mean_delta_high": (
                    paired_ci[1] if paired_ci else None
                ),
                "paired_prob_mean_delta_gt_zero": paired.get(
                    "prob_mean_delta_gt_zero"
                ),
                "paired_moving_block_size": moving_block.get("block_size"),
                "paired_ci95_mean_delta_block_low": (
                    block_ci[0] if block_ci else None
                ),
                "paired_ci95_mean_delta_block_high": (
                    block_ci[1] if block_ci else None
                ),
            }
        )
    return rows


def breakdown_rows(
    scenario_order: Sequence[str],
    metrics_by_name: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for name in scenario_order:
        breakdowns = metrics_by_name[name].get("breakdowns", {})
        for dimension, groups in breakdowns.items():
            if not isinstance(groups, dict):
                continue
            for group, stats in groups.items():
                rows.append(
                    {
                        "scenario": name,
                        "dimension": dimension,
                        "group": group,
                        "n": stats.get("n"),
                        "pnl_sol": stats.get("pnl_sol"),
                        "mean_pnl_sol": stats.get("mean_pnl_sol"),
                        "mean_return": stats.get("mean_return"),
                        "median_return": stats.get("median_return"),
                        "win_rate": stats.get("win_rate"),
                        "profit_factor": stats.get("profit_factor"),
                    }
                )
    return rows


def build_optimization_payload(
    *,
    parity: dict[str, Any],
    split_assigner: dict[str, Any],
    stages: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    return {
        "schema": "historical_research_optimizer_v1",
        "research_only": True,
        "parity_passed": bool(parity.get("passed")),
        "parity_gate": (
            "Entry/exit delay optimization was only allowed after zero-delay "
            "frozen-strategy parity passed."
        ),
        "split_assigner": split_assigner,
        "selection_rule": (
            "Select on the chronological validation split only, using one "
            "fixed validation decision set: the zero-delay direct-pool "
            "baseline's validation decision keys. Each candidate is compared "
            "with that baseline on the same decisions: closed trades use "
            "pnl_sol; a filled entry with a failed/missing exit is "
            "conservatively valued at -notional_sol (total position loss); an "
            "unfilled/missing entry is valued at 0.0 (no position taken). "
            "Eligibility requires the fixed decision count and candidate "
            "closed count >= min_selection_trades, entry coverage >= "
            "min_entry_coverage of baseline entries, and exit coverage >= "
            "min_exit_coverage of the candidate's filled entries. Rank by "
            "paired validation mean delta versus the baseline, then paired "
            "total delta, conservative candidate PnL, fewer failed exits, "
            "higher exit coverage, higher entry coverage, more better trades, "
            "then scenario name. The chronological test split is never used "
            "to select parameters."
        ),
        "failed_exit_selection_policy": FAILED_EXIT_SELECTION_POLICY,
        "stage_order": [
            name
            for name in (
                "entry_sweep",
                "exit_sweep",
                "hold_sweep",
                "combined_matrix",
            )
            if name in stages
        ]
        + [
            name
            for name in stages
            if name
            not in (
                "entry_sweep",
                "exit_sweep",
                "hold_sweep",
                "combined_matrix",
            )
        ],
        "stages": stages,
    }


def write_markdown_summary(
    path: Path,
    *,
    config_payload: dict[str, Any],
    archive_manifest: dict[str, Any],
    filtered_manifest: dict[str, Any],
    normalization_manifest: dict[str, Any] | None,
    parity: dict[str, Any],
    scenario_order: Sequence[str],
    scenario_meta: dict[str, dict[str, Any]],
    metrics_by_name: dict[str, dict[str, Any]],
    common_by_name: dict[str, dict[str, Any]],
    optimization: dict[str, Any],
    adverse_cases: Sequence[dict[str, Any]],
    rejected_executions: dict[str, Any],
    run_dir: Path,
    elapsed_s: float,
) -> None:
    lines: list[str] = []
    lines.append("# Historical Replay Delay Optimizer Summary")
    lines.append("")
    lines.append(f"- Run directory: `{run_dir}`")
    lines.append(f"- Generated (UTC): {utc_now_iso()}")
    lines.append(f"- Elapsed: {elapsed_s:.1f} s")
    lines.append("- Scope: strictly read-only historical research; no wallet, signing, broadcasting, or live/paper strategy mutation.")
    lines.append("")
    lines.append("## Provenance and modeled quantities (read before using results)")
    for key, label in config_payload.get("provenance_labels", {}).items():
        lines.append(f"- **{key}**: {label}")
    lines.append("- Price-mark baseline PnL is measured from archival Pool API prints; it is **not** a historical Jupiter fill.")
    lines.append("- Direct-pool PnL is a **reconstructed/modeled** constant-product fill using the project `ExecutionSimulator` / direct quote formulas on archival reserves; it is **not** an actual historical Jupiter fill.")
    lines.append("- `localTimestamp` is preserved for provenance only and never treated as bot latency.")
    lines.append("")

    lines.append("## Data coverage and ingestion")
    lines.append(f"- Replay root: `{config_payload.get('replay_root')}`")
    lines.append(f"- Days: {', '.join(config_payload.get('days', [])) or 'n/a'}; hours: {config_payload.get('hours')}")
    lines.append(
        f"- Expected hourly archives: {archive_manifest.get('files_expected')} · "
        f"present: {archive_manifest.get('files_present')} · "
        f"missing: {len(archive_manifest.get('missing_hours', []))} · "
        f"corrupt: {len(archive_manifest.get('corrupt_hours', []))}"
    )
    lines.append(
        f"- Filtered cache files: {filtered_manifest.get('files_present')} · "
        f"reused verified: {filtered_manifest.get('files_reused')} · "
        f"newly filtered: {filtered_manifest.get('files_filtered')}"
    )
    source_stats = archive_manifest.get("stats", {})
    lines.append(
        f"- Source scan counters (malformed/empty/read errors): "
        f"{ {k: v for k, v in source_stats.items() if 'malformed' in k or 'empty' in k or 'read_error' in k or 'error' in k} }"
    )
    if normalization_manifest:
        lines.append(
            f"- Normalized candidate events: {normalization_manifest.get('normalized_rows')} rows "
            f"from {normalization_manifest.get('raw_events_seen')} kept raw lines; "
            f"normalization counters: {normalization_manifest.get('normalization_stats')}"
        )
        lines.append(
            f"- Normalized artifact: `{normalization_manifest.get('path')}` "
            f"(sha256 `{normalization_manifest.get('compressed_sha256')}`); raw lines preserved in filtered cache."
        )
    lines.append("")

    strategy = config_payload.get("strategy", {})
    lines.append("## Frozen strategy contract and latency model")
    lines.append(f"- Rule: `{strategy.get('rule_id')}`")
    lines.append(
        f"- Trigger: `action == migrate`, quote `{strategy.get('quote_mint')}`, "
        f"`quoteInPool >= {strategy.get('min_liquidity_sol')}` SOL, pools {strategy.get('allowed_pools')}."
    )
    lines.append(
        f"- Entry: first qualifying BUY print for the mint matching the migration poolId; "
        f"decision deadline {strategy.get('entry_deadline_ms')} ms from migration; "
        f"entry window {strategy.get('entry_window_ms')} ms; "
        f"notional >= {strategy.get('min_notional_sol')} SOL and first-print bounds "
        f"[{strategy.get('min_first_print_sol')}, {strategy.get('max_first_print_sol')}) SOL."
    )
    lines.append(
        f"- Exit: fixed horizon {strategy.get('horizon_ms')} ms; freshness {strategy.get('freshness_ms')} ms; "
        f"notional {strategy.get('notional_sol')} SOL; flat baseline fee {strategy.get('fee')} per side; "
        f"starting ledger balance {strategy.get('starting_sol')} SOL; max_open {strategy.get('max_open')}."
    )
    latency = config_payload.get("latency", {})
    bundle = config_payload.get("bundle", {})
    lines.append(
        "- Timing anchor: entry delay is measured from the **first qualifying BUY print decision point**, never the migration event."
    )
    lines.append(
        "- No double counting: total entry delay = strategy delay + modeled entry feed latency + modeled entry execution latency; "
        "total exit delay = strategy exit delay + modeled exit feed latency + modeled exit execution latency."
    )
    lines.append(
        f"- Configured latency components (ms): entry feed {latency.get('entry_feed_latency_ms')}, "
        f"entry execution {latency.get('entry_execution_latency_ms')}, "
        f"exit feed {latency.get('exit_feed_latency_ms')}, exit execution {latency.get('exit_execution_latency_ms')}."
    )
    lines.append(
        "- Holding semantics: `exit_decision_ts = actual adjusted entry execution timestamp + hold_ms`; "
        "`exit_execution_target = exit_decision_ts + total exit delay`. An exit delay therefore adds exposure time."
    )
    lines.append(
        f"- Suspected bundle guard: enabled={bundle.get('enabled')}, window={bundle.get('window_ms')} ms, "
        f"min_transactions={bundle.get('min_transactions')}, max_span={bundle.get('max_span_ms')} ms, "
        f"same_block={bundle.get('require_same_block')}; modeled executions are deferred outside suspected clusters, "
        "never inserted inside one. This is a heuristic, not proof of a Jito bundle."
    )
    lines.append(
        "- Direct-pool fills reuse `ExecutionSimulator.advance_before` (snapshots strictly earlier than execution time), "
        "shadow-reserve deltas, modeled pool/route fees, reserve impact and exact token accounting; unsupported pools/stale states are rejected explicitly."
    )
    lines.append("")

    lines.append("## Zero-delay parity gate")
    lines.append(f"- **Passed: {parity.get('passed')}**")
    lines.append(
        f"- Compared against `v9_stop_study.replay` on the selected corpus with the upper first-print cap disabled for parity "
        f"(cap-active baseline skip count `first_print_too_large` = {parity.get('upper_cap_effect_skips')})."
    )
    lines.append(
        f"- Entries ours/reference: {parity.get('summary', {}).get('our_entries')}/"
        f"{parity.get('summary', {}).get('reference_entries')} · "
        f"skips equal: {parity.get('summary', {}).get('skips_equal')} · "
        f"censored equal: {parity.get('summary', {}).get('censored_equal')} · "
        f"print-mark PnL mismatches: {parity.get('summary', {}).get('print_mark_pnl_mismatches')}"
    )
    lines.append(
        f"- Parity print-mark total PnL (upper first-print cap disabled) "
        f"ours/reference: "
        f"{parity.get('summary', {}).get('our_print_mark_pnl_sol')} / "
        f"{parity.get('summary', {}).get('reference_print_mark_pnl_sol')} SOL."
    )
    frozen_baseline = metrics_by_name.get("frozen_print_zero_delay")
    if frozen_baseline:
        parity_entries = parity.get("summary", {}).get("our_entries")
        upper_cap_skips = parity.get("upper_cap_effect_skips")
        baseline_config_cap = parity.get("upper_cap_effect", {}).get(
            "baseline_config_max_first_print_sol"
        )
        cap_text = (
            f"{baseline_config_cap} SOL cap"
            if baseline_config_cap is not None
            else "frozen cap"
        )
        baseline_decisions = frozen_baseline["counts"]["decisions_total"]
        arithmetic = ""
        if (
            isinstance(parity_entries, int)
            and isinstance(upper_cap_skips, int)
            and parity_entries - upper_cap_skips == baseline_decisions
        ):
            arithmetic = (
                f" ({parity_entries} cap-disabled entries - "
                f"{upper_cap_skips} `first_print_too_large` skips = "
                f"{baseline_decisions} cap-active decisions)"
            )
        lines.append(
            "- **Print-mark population reconciliation**: the parity total above "
            f"runs with the upper first-print cap disabled over {parity_entries} "
            "entries, whereas the `frozen_print_zero_delay` baseline row below "
            f"applies the frozen {cap_text} "
            f"(cap-active skips `first_print_too_large` = {upper_cap_skips}; "
            f"decisions {baseline_decisions}, closed "
            f"{frozen_baseline['counts']['closed']}, PnL "
            f"{frozen_baseline['pnl_sol']} SOL){arithmetic}. The two totals are "
            "therefore different populations (cap-disabled parity vs cap-active "
            "frozen baseline), not conflicting measurements of the same sample."
        )
    lines.append("")

    lines.append("## Baseline (zero delay, 30 s horizon)")
    baseline_names = list(
        optimization.get("baseline_scenarios")
        or ["frozen_print_zero_delay", "direct_zero_delay_h30s"]
    )
    baseline_rows = []
    for name in baseline_names:
        if name in metrics_by_name:
            metrics = metrics_by_name[name]
            counts = metrics["counts"]
            costs = metrics["costs"]
            baseline_rows.append(
                [
                    name,
                    metrics.get("scenario", {}).get("execution_model"),
                    counts["decisions_total"],
                    counts["entry_filled"],
                    counts["closed"],
                    counts["entry_rejected_or_missing"],
                    counts["exit_rejected_or_missing"],
                    _fmt(metrics["pnl_sol"]),
                    _fmt(metrics["mean_pnl_sol"]),
                    _fmt(metrics["median_return"]),
                    _fmt(metrics["win_rate"]),
                    _fmt(metrics["profit_factor"]),
                    _fmt(metrics["equity"]["max_drawdown_sol"]),
                    _fmt(costs["avg_fee_cost_sol"], 6),
                    _fmt(costs["avg_impact_cost_sol"], 6),
                ]
            )
    lines.append(
        _table(
            [
                "scenario",
                "model",
                "decisions",
                "entry_filled",
                "closed",
                "entry_rej/miss",
                "exit_rej/miss",
                "PnL SOL",
                "mean PnL",
                "median ret",
                "win rate",
                "PF",
                "max DD SOL",
                "avg fee SOL",
                "avg impact SOL",
            ],
            baseline_rows,
        )
    )
    lines.append("")

    def stage_table(stage_name: str, title: str) -> None:
        stage = optimization.get("stages", {}).get(stage_name)
        if not stage:
            return
        lines.append(f"## {title}")
        rows = []
        for item in stage.get("candidates", []):
            name = item["scenario"]
            metrics = metrics_by_name.get(name)
            if not metrics:
                continue
            common = common_by_name.get(name)
            rows.append(
                [
                    item.get("entry_delay_ms"),
                    item.get("exit_delay_ms"),
                    item.get("hold_ms"),
                    metrics["closed"],
                    metrics["counts"]["entry_rejected_or_missing"],
                    metrics["counts"]["exit_rejected_or_missing"],
                    _fmt(metrics["pnl_sol"]),
                    _fmt(metrics["mean_pnl_sol"]),
                    _fmt(metrics["win_rate"]),
                    _fmt(metrics["profit_factor"]),
                    _fmt(metrics["breakdowns"]["by_split"]["validation"]["pnl_sol"]),
                    _fmt(metrics["breakdowns"]["by_split"]["validation"]["mean_pnl_sol"]),
                    _fmt(item.get("selection_delta_mean_sol"), 6),
                    _fmt(item.get("selection_entry_coverage"), 3),
                    _fmt(item.get("selection_exit_coverage"), 3),
                    _fmt(metrics["breakdowns"]["by_split"]["test"]["pnl_sol"]),
                    _fmt(common["delta_pnl_sol"]) if common else "n/a",
                    (
                        f"{common['better_trades']}/{common['worse_trades']}/"
                        f"{common['tied_trades']}"
                        if common
                        else "n/a"
                    ),
                ]
            )
        lines.append(
            _table(
                [
                    "entry ms",
                    "exit ms",
                    "hold ms",
                    "closed",
                    "entry rej",
                    "exit rej",
                    "full PnL",
                    "full mean",
                    "win",
                    "PF",
                    "val PnL",
                    "val mean",
                    "val paired delta",
                    "val entry cov",
                    "val exit cov",
                    "test PnL",
                    "full common delta",
                    "common B/W/T",
                ],
                rows,
            )
        )
        selected = stage.get("selected")
        if selected:
            lines.append(
                f"\nSelected on validation: **{selected.get('scenario')}** "
                f"(selection split used: {selected.get('selection_split_used')}; "
                f"paired validation delta mean "
                f"{selected.get('selection_delta_mean_sol')} SOL on "
                f"{selected.get('validation_decision_count')} fixed decisions; "
                f"entry coverage {selected.get('selection_entry_coverage')}, "
                f"exit coverage {selected.get('selection_exit_coverage')}; "
                f"closed-only validation mean PnL "
                f"{selected.get('validation_mean_pnl_sol')})."
            )
        lines.append("")

    stage_table("entry_sweep", "Entry delay sweep (exit delay 0, hold 30 s)")
    stage_table("exit_sweep", "Exit delay sweep (entry delay 0, hold 30 s)")
    stage_table("hold_sweep", "Holding-period sweep after delay validation (zero delays)")
    matrix_stage = optimization.get("stages", {}).get("combined_matrix") or {}
    matrix_hold_ms = matrix_stage.get("hold_ms")
    matrix_hold_text = (
        f"{matrix_hold_ms} ms" if matrix_hold_ms is not None else "validation-selected hold"
    )
    stage_table(
        "combined_matrix",
        "Combined entry × exit delay matrix "
        f"(hold {matrix_hold_text}, after independent validation)",
    )

    final = optimization.get("final_selected") or {}
    if final:
        lines.append("## Final selected combination (validation-selected; test untouched)")
        name = final.get("scenario")
        if not name:
            lines.append(f"- No final scenario selected: {final.get('basis')}")
            lines.append("")
        if name and name in metrics_by_name:
            metrics = metrics_by_name[name]
            lines.append(
                f"- Scenario: **{name}** · basis: {final.get('basis')} · "
                f"parity gate passed: {optimization.get('parity_passed')}"
            )
            by_split = metrics["breakdowns"]["by_split"]
            rows = []
            for split_name in ("train", "validation", "test"):
                stats = by_split[split_name]
                rows.append(
                    [
                        split_name,
                        stats["n"],
                        _fmt(stats["pnl_sol"]),
                        _fmt(stats["mean_pnl_sol"]),
                        _fmt(stats["median_return"]),
                        _fmt(stats["win_rate"]),
                        _fmt(stats["profit_factor"]),
                    ]
                )
            rows.append(
                [
                    "full",
                    metrics["closed"],
                    _fmt(metrics["pnl_sol"]),
                    _fmt(metrics["mean_pnl_sol"]),
                    _fmt(metrics["median_return"]),
                    _fmt(metrics["win_rate"]),
                    _fmt(metrics["profit_factor"]),
                ]
            )
            lines.append(
                _table(
                    ["split", "n", "PnL SOL", "mean PnL", "median ret", "win rate", "PF"],
                    rows,
                )
            )
            ci = metrics["bootstrap"].get("ci95_mean_pnl_sol")
            lines.append(
                f"- Equity: ending {metrics['equity']['ending_balance_sol']} SOL from "
                f"{metrics['equity']['starting_balance_sol']} SOL; max drawdown "
                f"{metrics['equity']['max_drawdown_sol']} SOL "
                f"({metrics['equity']['max_drawdown_pct']}%)."
            )
            block = metrics["bootstrap"].get("moving_block") or {}
            lines.append(
                f"- Absolute bootstrap 95% CI mean PnL: {ci}; median return CI: "
                f"{metrics['bootstrap'].get('ci95_median_return')}; resamples "
                f"{metrics['bootstrap'].get('resamples')}, seed {metrics['bootstrap'].get('seed')}. "
                f"Moving-block absolute mean PnL CI (block size "
                f"{block.get('block_size')} trades): {block.get('ci95_mean_pnl_sol')}."
            )
            costs = metrics["costs"]
            lines.append(
                f"- Modeled costs on closed trades: total fees {costs['total_fee_cost_sol']} SOL; "
                f"total price-impact cost {costs['total_impact_cost_sol']} SOL; "
                f"avg entry impact {_fmt(costs['avg_entry_price_impact_bps'])} bps, "
                f"avg exit impact {_fmt(costs['avg_exit_price_impact_bps'])} bps."
            )
        lines.append("")

    reference_name = optimization.get("reference_scenario") or "direct_zero_delay_h30s"
    final_name = final.get("scenario")
    if (
        final_name
        and final_name in metrics_by_name
        and final_name in common_by_name
        and reference_name in metrics_by_name
    ):
        selected_metrics = metrics_by_name[final_name]
        baseline_metrics = metrics_by_name[reference_name]
        common = common_by_name[final_name]
        paired = common.get("paired_bootstrap") or {}
        moving_block = paired.get("moving_block") or {}
        split_breakdown = common.get("split_breakdown") or {}
        lines.append("## Paired comparison versus zero-delay direct-pool baseline")
        lines.append(
            f"- Scenario under test: `{final_name}`; paired reference: `{reference_name}`. "
            "The paired delta is `scenario PnL - baseline PnL` for the same closed "
            "decision key; only the common closed intersection is used."
        )
        lines.append(
            f"- Full-sample common intersection: n = {common['common_closed_trades']}; "
            f"better/worse/tied = {common['better_trades']}/{common['worse_trades']}/"
            f"{common['tied_trades']} (sum = "
            f"{common['better_trades'] + common['worse_trades'] + common['tied_trades']}); "
            f"scenario-only closed = {common['scenario_only_closed_count']}, "
            f"baseline-only closed = {common['reference_only_closed_count']}."
        )
        paired_ci = paired.get("ci95_mean_delta_sol")
        block_ci = moving_block.get("ci95_mean_delta_sol")
        lines.append(
            f"- Paired bootstrap 95% CI for mean per-trade delta: iid {paired_ci}; "
            f"moving-block {block_ci} (block size {moving_block.get('block_size')}; "
            f"resamples {paired.get('resamples')}, iid seed {paired.get('seed')}, "
            f"block seed {moving_block.get('seed')}); "
            f"P(mean delta > 0) = {paired.get('prob_mean_delta_gt_zero')} (iid), "
            f"{moving_block.get('prob_mean_delta_gt_zero')} (moving-block)."
        )
        paired_rows = []
        for label in ("full", "train", "validation", "test"):
            if label == "full":
                all_selected_n = selected_metrics["closed"]
                all_baseline_n = baseline_metrics["closed"]
                all_selected_pnl = selected_metrics["pnl_sol"]
                all_baseline_pnl = baseline_metrics["pnl_sol"]
                subset = {
                    "n": common["common_closed_trades"],
                    "delta_pnl_sol": common["delta_pnl_sol"],
                    "better_trades": common["better_trades"],
                    "worse_trades": common["worse_trades"],
                    "tied_trades": common["tied_trades"],
                    "paired_bootstrap": paired,
                }
            else:
                all_selected_n = selected_metrics["breakdowns"]["by_split"][label]["n"]
                all_baseline_n = baseline_metrics["breakdowns"]["by_split"][label]["n"]
                all_selected_pnl = selected_metrics["breakdowns"]["by_split"][label][
                    "pnl_sol"
                ]
                all_baseline_pnl = baseline_metrics["breakdowns"]["by_split"][label][
                    "pnl_sol"
                ]
                subset = split_breakdown.get(label) or {}
            subset_paired = subset.get("paired_bootstrap") or {}
            subset_mb = subset_paired.get("moving_block") or {}
            paired_rows.append(
                [
                    label,
                    all_selected_n,
                    all_baseline_n,
                    _fmt(all_selected_pnl),
                    _fmt(all_baseline_pnl),
                    _fmt(all_selected_pnl - all_baseline_pnl, 6),
                    subset.get("n", "n/a"),
                    _fmt(subset.get("delta_pnl_sol"), 6),
                    (
                        f"{subset.get('better_trades')}/{subset.get('worse_trades')}/"
                        f"{subset.get('tied_trades')}"
                        if subset
                        else "n/a"
                    ),
                    _fmt_ci(subset_paired.get("ci95_mean_delta_sol")),
                    _fmt_ci(subset_mb.get("ci95_mean_delta_sol")),
                ]
            )
        lines.append(
            _table(
                [
                    "subset",
                    "all-closed n sel",
                    "all-closed n base",
                    "sel PnL",
                    "base PnL",
                    "all-closed delta",
                    "common n",
                    "common delta",
                    "B/W/T",
                    "paired mean CI iid",
                    "paired mean CI block",
                ],
                paired_rows,
            )
        )
        full_all_delta = selected_metrics["pnl_sol"] - baseline_metrics["pnl_sol"]
        test_all_delta = (
            selected_metrics["breakdowns"]["by_split"]["test"]["pnl_sol"]
            - baseline_metrics["breakdowns"]["by_split"]["test"]["pnl_sol"]
        )
        test_common_delta = (
            split_breakdown.get("test") or {}
        ).get("delta_pnl_sol")
        test_common = split_breakdown.get("test") or {}
        lines.append(
            f"- **Delta reconciliation:** full-sample all-closed PnL delta = "
            f"{full_all_delta:.6f} SOL; full-sample common-intersection delta = "
            f"{common['delta_pnl_sol']:.6f} SOL. Test-split all-closed PnL delta = "
            f"{test_all_delta:.6f} SOL; test-split common-intersection delta = "
            f"{_fmt(test_common_delta, 6)} SOL. The full-sample figure spans the "
            "train, validation and test splits and is the column shown in the sweep "
            "tables; it is **not** the test-only delta. The test delta is the "
            "untouched chronological holdout difference only."
        )
        lines.append(
            f"- Test-split paired counts: better/worse/tied = "
            f"{test_common.get('better_trades', 'n/a')}/"
            f"{test_common.get('worse_trades', 'n/a')}/"
            f"{test_common.get('tied_trades', 'n/a')} across "
            f"{test_common.get('n', 'n/a')} common test trades. Full-sample counts "
            f"reconcile {common['better_trades']} + {common['worse_trades']} + "
            f"{common['tied_trades']} = "
            f"{common['better_trades'] + common['worse_trades'] + common['tied_trades']} "
            "common trades; tied trades are exact per-trade PnL equality."
        )
        lines.append(
            "- Absolute mean-PnL bootstrap CIs and the paired delta bootstrap CI "
            "answer different questions: the absolute interval describes the level "
            "of scenario returns; the paired interval tests whether the scenario "
            "improves on the zero-delay baseline."
        )
        lines.append("")

    lines.append("## Chronological splits and selection")
    split_info = optimization.get("split_assigner", {})
    lines.append(f"- Split mode: `{split_info.get('mode')}` — {split_info.get('note')}")
    lines.append(f"- Day mapping: `{split_info.get('day_splits')}`")
    lines.append(
        "- Selection rule: validation split only on a fixed validation decision "
        "set shared with the zero-delay direct-pool baseline, ranked by paired "
        "delta with explicit entry/exit coverage and conservative "
        f"failed-exit valuation ({FAILED_EXIT_SELECTION_POLICY}); see "
        "`optimization.json`. The test split is reported as untouched "
        "chronological holdout."
    )
    stage_map = optimization.get("stages", {}) or {}

    def _stage_selected(stage_name: str) -> Any:
        stage_obj = stage_map.get(stage_name) or {}
        return (stage_obj.get("selected") or {}).get("scenario")

    lines.append(
        f"- Independent selections: entry `{_stage_selected('entry_sweep')}`, "
        f"exit `{_stage_selected('exit_sweep')}`, "
        f"hold `{_stage_selected('hold_sweep')}`, "
        f"matrix `{_stage_selected('combined_matrix')}`."
    )
    lines.append("")

    lines.append("## Rejected / missing executions")
    lines.append(
        "Detailed examples are in `rejected_executions.json`; per-scenario reason counts are in `scenario_metrics.json`. "
        "Rejected/missing legs are excluded from closed-trade PnL and reported as unmatched counts in `common_subset.json`."
    )
    selected_names = [item["scenario"] for item in optimization.get("stages", {}).get("combined_matrix", {}).get("candidates", [])[:3]]
    for name in selected_names:
        metrics = metrics_by_name.get(name)
        if not metrics:
            continue
        counts = metrics["counts"]
        lines.append(
            f"- `{name}`: decisions {counts['decisions_total']}, closed {counts['closed']}, "
            f"entry rejected/missing {counts['entry_rejected_or_missing']} {counts['entry_rejection_reasons']}, "
            f"exit rejected/missing {counts['exit_rejected_or_missing']} {counts['exit_rejection_reasons']}, "
            f"bundle-deferred entries/exits {counts['bundle_deferred_entries']}/{counts['bundle_deferred_exits']}."
        )
    lines.append("")

    lines.append("## Severe adverse-selection cases")
    lines.append(
        "Common-trade PnL deteriorations versus the zero-delay direct-pool baseline; full list in `adverse_selection_cases.json`/`.csv`."
    )
    if adverse_cases:
        rows = []
        for case in adverse_cases[:15]:
            rows.append(
                [
                    case.get("scenario"),
                    case.get("mint"),
                    case.get("decision_ts"),
                    _fmt(case.get("delta_pnl_sol"), 6),
                    _fmt(case.get("base_pnl_sol"), 6),
                    _fmt(case.get("scenario_pnl_sol"), 6),
                    _fmt(case.get("entry_price_change_pct"), 3),
                    case.get("entry_bundle_deferral_ms"),
                    case.get("exit_bundle_deferral_ms"),
                ]
            )
        lines.append(
            _table(
                [
                    "scenario",
                    "mint",
                    "decision ts",
                    "delta PnL",
                    "base PnL",
                    "scenario PnL",
                    "entry px change %",
                    "entry bundle ms",
                    "exit bundle ms",
                ],
                rows,
            )
        )
    else:
        lines.append("- No negative-delta common trades were recorded.")
    lines.append("")

    lines.append("## Artifacts")
    key_files = [
        "config.json",
        "archive_manifest.json",
        "filtered_cache_manifest.json",
        "ingest_stats.json",
        "candidate_migrations.json",
        "migrations.jsonl",
        "normalized_events_manifest.json",
        "normalized_events.jsonl.zst",
        "strategy_replay.json",
        "parity.json",
        "split_manifest.json",
        "scenario_definitions.json",
        "scenario_metrics.json",
        "scenario_metrics.csv",
        "common_subset.json",
        "common_subset.csv",
        "breakdowns.csv",
        "equity_curves.csv",
        "trades.jsonl",
        "rejected_executions.json",
        "adverse_selection_cases.json",
        "adverse_selection_cases.csv",
        "optimization.json",
    ]
    for name in key_files:
        target = run_dir / name
        marker = "present" if target.exists() else "not generated"
        lines.append(f"- `{name}` ({marker})")
    lines.append(
        "- `output_manifest.json` (written last; hashes and sizes of all artifacts)"
    )
    lines.append("")
    lines.append("## Caveats")
    lines.append("- All delay, fee, impact, and bundle-ordering numbers are modeled research quantities, not live execution measurements.")
    lines.append("- Direct-pool fills depend on archival reserve snapshots and strict `< execution timestamp` snapshot cutoffs; very short delays can reject when no strictly earlier snapshot exists.")
    lines.append("- Print-mark baseline uses matching-pool prints and a 1.25% per-side flat fee, matching the frozen `v9_stop_study` convention.")
    lines.append("- Results are historical and in-sample over the selected archives; the chronological test split is the only untouched holdout.")
    lines.append("- This subsystem is read-only and isolated; it does not modify paper/live strategy parameters or outputs.")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def build_output_manifest(
    run_dir: Path,
    *,
    config_path: Path,
    started_at: str,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    artifacts: list[dict[str, Any]] = []
    for file_path in sorted(run_dir.rglob("*")):
        if not file_path.is_file():
            continue
        if file_path.name == "output_manifest.json":
            continue
        artifacts.append(
            {
                "path": str(file_path.relative_to(run_dir)),
                "size": file_path.stat().st_size,
                "sha256": sha256_file(file_path),
            }
        )
    try:
        import subprocess

        git_commit = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], stderr=subprocess.DEVNULL
        ).decode().strip()
        git_status = subprocess.check_output(
            ["git", "status", "--porcelain"], stderr=subprocess.DEVNULL
        ).decode().strip()
        dirty = bool(git_status)
    except Exception:
        git_commit = None
        dirty = None
    payload = {
        "schema": "historical_research_output_manifest_v1",
        "created_utc": utc_now_iso(),
        "started_utc": started_at,
        "research_only": True,
        "config_path": str(config_path.name),
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "git_commit": git_commit,
        "git_worktree_dirty": dirty,
        "extra": extra or {},
        "artifact_count": len(artifacts),
        "total_bytes": sum(item["size"] for item in artifacts),
        "artifacts": artifacts,
    }
    write_json(run_dir / "output_manifest.json", payload)
    return payload


__all__ = [
    "utc_now_iso",
    "write_json",
    "write_jsonl",
    "write_csv",
    "scenario_metrics_rows",
    "common_subset_rows",
    "breakdown_rows",
    "build_optimization_payload",
    "write_markdown_summary",
    "build_output_manifest",
]
