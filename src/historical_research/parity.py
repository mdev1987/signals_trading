"""Zero-delay frozen-strategy parity against ``v9_stop_study.replay``.

The frozen research baseline extends the v9 state machine with an upper
first-print bound (``max_first_print_sol = 10 SOL``). ``v9_stop_study.StudyConfig``
has no equivalent field, so parity is checked on the exact shared rule set by
disabling that extension, and the extension's marginal effect is reported
separately in the same artifact.
"""

from __future__ import annotations

import math
from dataclasses import asdict, replace
from typing import Any, Iterable, Sequence

from pathlib import Path

from v9_stop_study import (
    StudyConfig,
    replay as v9_replay,
    simulate_exit as v9_simulate_exit,
)

from .config import ResearchConfig
from .engine import LoadedCorpus
from .ingest import iter_filtered_raw_events
from .replay import (
    Decision,
    evaluate_print_mark,
    replay_strategy,
)


def _close(a: Any, b: Any, *, rel_tol: float = 1e-12, abs_tol: float = 1e-15) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, bool) or isinstance(b, bool):
        return a == b
    try:
        fa = float(a)
        fb = float(b)
    except (TypeError, ValueError):
        return a == b
    if not (math.isfinite(fa) and math.isfinite(fb)):
        return fa == fb
    return math.isclose(fa, fb, rel_tol=rel_tol, abs_tol=abs_tol)


def _decision_key_from_ours(decision: Decision) -> tuple[Any, ...]:
    return (
        decision.mint,
        int(decision.trigger_ts),
        int(decision.decision_ts),
        decision.pool_id,
    )


def _decision_key_from_v9(entry: Any) -> tuple[Any, ...]:
    return (
        str(entry.mint),
        int(entry.trigger_ts),
        int(entry.entry_ts),
        str(entry.pool_id),
    )


def _matches_marks(
    ours: Sequence[tuple[int, float]],
    reference: Sequence[tuple[int, float]],
) -> bool:
    if len(ours) != len(reference):
        return False
    for (our_ts, our_px), (ref_ts, ref_px) in zip(ours, reference):
        if int(our_ts) != int(ref_ts) or not _close(our_px, ref_px, abs_tol=0.0):
            return False
    return True


def run_strategy_parity(
    cache_files: Sequence[Path],
    config: ResearchConfig,
    loaded: LoadedCorpus,
    *,
    hold_ms: int | None = None,
    mismatch_limit: int = 25,
) -> dict[str, Any]:
    """Replay the shared rule set both ways and compare every decision/mark."""
    strategy = config.strategy
    hold = int(hold_ms if hold_ms is not None else strategy.horizon_ms)
    parity_strategy = replace(strategy, max_first_print_sol=0.0)

    stream_ours: Iterable[dict[str, Any]] = iter_filtered_raw_events(
        cache_files, dedupe_window_ms=config.dedupe_window_ms
    )
    our_nocap = replay_strategy(stream_ours, parity_strategy, hold_ms=hold)

    reference_config = StudyConfig(
        min_liquidity_sol=float(strategy.min_liquidity_sol),
        allowed_pools=frozenset(strategy.allowed_pools),
        entry_deadline_ms=int(strategy.entry_deadline_ms),
        entry_window_ms=int(strategy.entry_window_ms),
        min_notional_sol=float(strategy.min_notional_sol),
        min_first_print_sol=float(strategy.min_first_print_sol),
        horizon_ms=int(hold),
        tick_ms=250,
        freshness_ms=int(strategy.freshness_ms),
        max_open=int(strategy.max_open),
        notional_sol=float(strategy.notional_sol),
        fee=float(strategy.fee),
        entry_slippage_bps=0.0,
        exit_slippage_bps=0.0,
    )
    stream_v9: Iterable[dict[str, Any]] = iter_filtered_raw_events(
        cache_files, dedupe_window_ms=config.dedupe_window_ms
    )
    reference = v9_replay(stream_v9, reference_config)

    ours_sorted = sorted(our_nocap.decisions, key=_decision_key_from_ours)
    ref_sorted = sorted(reference["entries"], key=_decision_key_from_v9)

    mismatches: list[dict[str, Any]] = []

    def mismatch(kind: str, detail: dict[str, Any]) -> None:
        if len(mismatches) < mismatch_limit:
            mismatches.append({"kind": kind, **detail})

    if len(ours_sorted) != len(ref_sorted):
        mismatch(
            "entry_count",
            {
                "our_entries": len(ours_sorted),
                "reference_entries": len(ref_sorted),
            },
        )
    decisions_equal = len(ours_sorted) == len(ref_sorted)
    for index, (our_d, ref_e) in enumerate(zip(ours_sorted, ref_sorted)):
        if _decision_key_from_ours(our_d) != _decision_key_from_v9(ref_e):
            decisions_equal = False
            mismatch(
                "decision_key",
                {
                    "index": index,
                    "ours": list(_decision_key_from_ours(our_d)),
                    "reference": list(_decision_key_from_v9(ref_e)),
                },
            )
            continue
        field_checks = {
            "pool": (our_d.pool, str(ref_e.pool)),
            "mint": (our_d.mint, str(ref_e.mint)),
            "trigger_ts": (int(our_d.trigger_ts), int(ref_e.trigger_ts)),
            "decision_ts": (int(our_d.decision_ts), int(ref_e.entry_ts)),
            "pool_id": (our_d.pool_id, str(ref_e.pool_id)),
            "liquidity_sol": (our_d.liquidity_sol, ref_e.liquidity_sol),
            "mcap_sol": (our_d.mcap_sol, ref_e.mcap_sol),
            "first_print_sol": (our_d.first_print_sol, ref_e.first_print_sol),
            "entry_px": (our_d.entry_px, ref_e.entry_px),
            "first_print_signer": (
                our_d.first_print_signer,
                getattr(ref_e, "first_print_signer", None),
            ),
        }
        for field, (ours_value, ref_value) in field_checks.items():
            if field.endswith("_sol") or field == "entry_px":
                same = _close(ours_value, ref_value)
            else:
                same = ours_value == ref_value
            if not same:
                decisions_equal = False
                mismatch(
                    "entry_field",
                    {
                        "index": index,
                        "field": field,
                        "ours": ours_value,
                        "reference": ref_value,
                        "key": list(_decision_key_from_ours(our_d)),
                    },
                )
        if not _matches_marks(our_d.marks, ref_e.marks):
            decisions_equal = False
            mismatch(
                "marks",
                {
                    "index": index,
                    "ours_n": len(our_d.marks),
                    "reference_n": len(ref_e.marks),
                    "key": list(_decision_key_from_ours(our_d)),
                },
            )

    skips_equal = dict(our_nocap.skips) == dict(reference["skips"])
    if not skips_equal:
        mismatch(
            "skips",
            {"ours": dict(our_nocap.skips), "reference": dict(reference["skips"])},
        )
    censored_equal = int(our_nocap.censored) == int(reference["censored"])
    if not censored_equal:
        mismatch(
            "censored",
            {"ours": our_nocap.censored, "reference": reference["censored"]},
        )
    event_counts_equal = int(our_nocap.events) == int(reference["events"])
    if not event_counts_equal:
        mismatch(
            "event_count",
            {"ours": our_nocap.events, "reference": reference["events"]},
        )

    print_mark_mismatches: list[dict[str, Any]] = []
    print_mark_mismatch_count = 0
    our_pnl_total = 0.0
    ref_pnl_total = 0.0
    max_abs_pnl_diff = 0.0
    for our_d, ref_e in zip(ours_sorted, ref_sorted):
        if _decision_key_from_ours(our_d) != _decision_key_from_v9(ref_e):
            continue
        mark = evaluate_print_mark(
            our_d,
            parity_strategy,
            hold_ms=hold,
            fee=parity_strategy.fee,
            freshness_ms=parity_strategy.freshness_ms,
        )
        ref_mark = v9_simulate_exit(
            entry_px=float(ref_e.entry_px),
            entry_ts=int(ref_e.entry_ts),
            marks=list(ref_e.marks),
            horizon_ms=hold,
            tick_ms=250,
            freshness_ms=parity_strategy.freshness_ms,
            fee=parity_strategy.fee,
            notional_sol=parity_strategy.notional_sol,
            stop_pct=None,
        )
        our_pnl_total += float(mark["pnl_sol"])
        ref_pnl_total += float(ref_mark["pnl_sol"])
        abs_diff = abs(float(mark["pnl_sol"]) - float(ref_mark["pnl_sol"]))
        max_abs_pnl_diff = max(max_abs_pnl_diff, abs_diff)
        exit_px_equal = (
            mark["exit_px"] is None and ref_mark["exit_px"] is None
        ) or (
            mark["exit_px"] is not None
            and ref_mark["exit_px"] is not None
            and _close(mark["exit_px"], ref_mark["exit_px"], abs_tol=0.0)
        )
        if (
            not exit_px_equal
            or mark["exit_reason"] != ref_mark["exit_reason"]
            or not _close(mark["pnl_sol"], ref_mark["pnl_sol"], abs_tol=1e-12)
            or not _close(mark["return_pct"], ref_mark["return_pct"], abs_tol=1e-12)
        ):
            print_mark_mismatch_count += 1
            if len(print_mark_mismatches) < mismatch_limit:
                print_mark_mismatches.append(
                    {
                        "key": list(_decision_key_from_ours(our_d)),
                        "ours": {
                            "exit_px": mark["exit_px"],
                            "exit_reason": mark["exit_reason"],
                            "return_pct": mark["return_pct"],
                            "pnl_sol": mark["pnl_sol"],
                        },
                        "reference": {
                            "exit_px": ref_mark["exit_px"],
                            "exit_reason": ref_mark["exit_reason"],
                            "return_pct": ref_mark["return_pct"],
                            "pnl_sol": ref_mark["pnl_sol"],
                        },
                    }
                )

    print_mark_ok = print_mark_mismatch_count == 0 and not print_mark_mismatches

    passed = bool(
        decisions_equal
        and skips_equal
        and censored_equal
        and event_counts_equal
        and print_mark_ok
    )

    baseline_replay = loaded.replays_by_hold.get(hold)
    baseline_entries = (
        len(baseline_replay.decisions) if baseline_replay is not None else None
    )
    baseline_too_large = (
        int(baseline_replay.skips.get("first_print_too_large", 0))
        if baseline_replay is not None
        else None
    )
    upper_cap_effect = {
        "baseline_config_max_first_print_sol": float(strategy.max_first_print_sol),
        "parity_config_max_first_print_sol": float(
            parity_strategy.max_first_print_sol
        ),
        "baseline_entries": baseline_entries,
        "parity_entries": len(our_nocap.decisions),
        "baseline_first_print_too_large_skips": baseline_too_large,
        "parity_first_print_too_large_skips": int(
            our_nocap.skips.get("first_print_too_large", 0)
        ),
        "cap_removed_entries": (
            len(our_nocap.decisions) - int(baseline_entries)
            if baseline_entries is not None
            else None
        ),
        "note": (
            "v9_stop_study.StudyConfig has no upper first-print cap; parity is "
            "verified with the cap disabled and the frozen 10 SOL cap extension "
            "is reported separately."
        ),
    }

    return {
        "schema": "historical_research_parity_v1",
        "passed": passed,
        "hold_ms": hold,
        "checks": {
            "decisions_equal": decisions_equal,
            "skips_equal": skips_equal,
            "censored_equal": censored_equal,
            "event_counts_equal": event_counts_equal,
            "print_mark_pnl_equal": print_mark_ok,
        },
        "summary": {
            "our_entries": len(ours_sorted),
            "reference_entries": len(ref_sorted),
            "decisions_equal": decisions_equal,
            "skips_equal": skips_equal,
            "censored_equal": censored_equal,
            "event_counts_equal": event_counts_equal,
            "our_events": int(our_nocap.events),
            "reference_events": int(reference["events"]),
            "our_skips": dict(our_nocap.skips),
            "reference_skips": dict(reference["skips"]),
            "our_censored": int(our_nocap.censored),
            "reference_censored": int(reference["censored"]),
            "print_mark_pnl_mismatches": int(print_mark_mismatch_count),
            "our_print_mark_pnl_sol": round(our_pnl_total, 12),
            "reference_print_mark_pnl_sol": round(ref_pnl_total, 12),
            "max_abs_pnl_diff_sol": max_abs_pnl_diff,
        },
        "upper_cap_effect": upper_cap_effect,
        "upper_cap_effect_skips": int(baseline_too_large or 0),
        "mismatches": mismatches,
        "print_mark_mismatches": print_mark_mismatches,
        "reference": {
            "module": "v9_stop_study.replay",
            "study_config": {
                **asdict(reference_config),
                "allowed_pools": sorted(reference_config.allowed_pools),
            },
        },
        "parity_strategy": {
            **parity_strategy.to_dict(),
            "allowed_pools": sorted(parity_strategy.allowed_pools),
        },
    }


__all__ = ["run_strategy_parity"]
