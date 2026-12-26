"""Deterministic historical research metrics, splits, CIs and adverse cases."""

from __future__ import annotations

import heapq
import math
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Sequence

from .config import ResearchConfig


# ---------------------------------------------------------------------------
# Chronological splits
# ---------------------------------------------------------------------------
def _utc_day(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc).date().isoformat()


def _split_counts(n: int, config: ResearchConfig) -> tuple[int, int, int]:
    if n <= 0:
        return 0, 0, 0
    if n < 3:
        # With fewer than three chronological buckets we still keep the first
        # part for training and the tail for validation; test stays empty and
        # is documented as such.
        train = max(1, int(round(n * config.splits.train_fraction)))
        train = min(train, n)
        validation = n - train
        return train, validation, 0
    test_fraction = max(0.0, 1.0 - config.splits.train_fraction - config.splits.validation_fraction)
    test_n = max(1, int(round(n * test_fraction)))
    val_n = max(1, int(round(n * config.splits.validation_fraction)))
    train_n = n - val_n - test_n
    while train_n < 1:
        if val_n > 1:
            val_n -= 1
        elif test_n > 1:
            test_n -= 1
        else:
            break
        train_n = n - val_n - test_n
    return max(0, train_n), max(1, val_n), max(1, test_n)


@dataclass(slots=True)
class SplitAssigner:
    mode: str
    day_splits: dict[str, str]
    train_ts_max: int | None
    validation_ts_max: int | None
    day_boundaries: dict[str, Any]
    reference_timestamps: int
    note: str

    def split_for(self, ts_ms: int) -> str:
        if self.mode == "calendar_days":
            day = _utc_day(int(ts_ms))
            mapped = self.day_splits.get(day)
            if mapped:
                return mapped
            max_train = self.day_boundaries.get("max_train_day")
            max_validation = self.day_boundaries.get("max_validation_day")
            if max_train and day <= max_train:
                return "train"
            if max_validation and day <= max_validation:
                return "validation"
            return "test"
        if self.mode == "chronological_quantiles":
            if self.train_ts_max is not None and int(ts_ms) <= self.train_ts_max:
                return "train"
            if self.validation_ts_max is not None and int(ts_ms) <= self.validation_ts_max:
                return "validation"
            return "test"
        return "train"

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "day_splits": dict(sorted(self.day_splits.items())),
            "train_ts_max": self.train_ts_max,
            "validation_ts_max": self.validation_ts_max,
            "day_boundaries": self.day_boundaries,
            "reference_decision_timestamps": self.reference_timestamps,
            "note": self.note,
        }


def build_split_assigner(
    reference_decisions: Sequence[Any],
    config: ResearchConfig,
) -> SplitAssigner:
    """Assign chronological train/validation/test splits.

    Calendar-day splits are used when at least three UTC entry-decision days
    exist in the selected corpus. Otherwise the reference decisions are split
    by chronological timestamp quantiles. Selection only ever reads the
    validation split; the test split is never used to choose parameters.
    """
    timestamps = sorted({int(d.decision_ts) for d in reference_decisions})
    days = sorted({_utc_day(ts) for ts in timestamps})
    if len(days) >= 3:
        train_n, val_n, test_n = _split_counts(len(days), config)
        train_days = days[:train_n]
        validation_days = days[train_n : train_n + val_n]
        test_days = days[train_n + val_n :]
        day_splits: dict[str, str] = {}
        for day in train_days:
            day_splits[day] = "train"
        for day in validation_days:
            day_splits[day] = "validation"
        for day in test_days:
            day_splits[day] = "test"
        return SplitAssigner(
            mode="calendar_days",
            day_splits=day_splits,
            train_ts_max=None,
            validation_ts_max=None,
            day_boundaries={
                "train_days": train_days,
                "validation_days": validation_days,
                "test_days": test_days,
                "max_train_day": train_days[-1] if train_days else None,
                "max_validation_day": validation_days[-1] if validation_days else None,
            },
            reference_timestamps=len(timestamps),
            note=(
                "Chronological UTC day split; train days first, then validation "
                "(parameter selection only), then untouched test days."
            ),
        )
    if not timestamps:
        return SplitAssigner(
            mode="empty",
            day_splits={},
            train_ts_max=None,
            validation_ts_max=None,
            day_boundaries={},
            reference_timestamps=0,
            note="No reference decisions; splits unavailable.",
        )
    train_n, val_n, test_n = _split_counts(len(timestamps), config)
    train_ts_max = timestamps[min(len(timestamps) - 1, max(0, train_n - 1))]
    validation_ts_max = timestamps[
        min(len(timestamps) - 1, max(0, train_n + val_n - 1))
    ]
    return SplitAssigner(
        mode="chronological_quantiles",
        day_splits={},
        train_ts_max=train_ts_max,
        validation_ts_max=validation_ts_max,
        day_boundaries={},
        reference_timestamps=len(timestamps),
        note=(
            "Fewer than three calendar days available; chronological timestamp "
            "quantile fallback used."
        ),
    )


# ---------------------------------------------------------------------------
# Basic statistics
# ---------------------------------------------------------------------------
def _profit_factor(pnls: Sequence[float]) -> float | None:
    gains = sum(p for p in pnls if p > 0)
    losses = -sum(p for p in pnls if p < 0)
    if losses <= 0:
        return None if gains <= 0 else float("inf")
    return round(gains / losses, 6)


def _quantile(sorted_values: Sequence[float], q: float) -> float | None:
    if not sorted_values:
        return None
    idx = min(len(sorted_values) - 1, max(0, int(q * len(sorted_values))))
    return sorted_values[idx]


def _compact_stats(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    if n == 0:
        return {
            "n": 0,
            "pnl_sol": 0.0,
            "mean_pnl_sol": None,
            "mean_return": None,
            "median_return": None,
            "win_rate": None,
            "profit_factor": None,
        }
    pnls = [float(r["pnl_sol"]) for r in rows]
    rets = sorted(float(r["return_pct"]) for r in rows)
    wins = sum(1 for p in pnls if p > 0)
    return {
        "n": n,
        "pnl_sol": round(sum(pnls), 9),
        "mean_pnl_sol": round(sum(pnls) / n, 9),
        "mean_return": round(sum(rets) / n, 9),
        "median_return": round(statistics.median(rets), 9),
        "win_rate": round(wins / n, 6),
        "profit_factor": _profit_factor(pnls),
    }


def _percentile(values: Sequence[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, int(q * len(ordered))))]


def _block_length(n: int, config: ResearchConfig) -> int:
    block_size = int(getattr(config, "block_bootstrap_block_size", 5) or 1)
    return max(1, min(block_size, max(1, n)))


def _bootstrap_ci(
    rows: Sequence[dict[str, Any]],
    config: ResearchConfig,
) -> dict[str, Any]:
    n = len(rows)
    block_size = _block_length(n, config)
    seed = int(config.bootstrap_seed)
    block_seed = seed + 1
    resamples = int(max(0, config.bootstrap_resamples))
    if n == 0 or resamples <= 0:
        return {
            "resamples": resamples,
            "seed": seed,
            "ci95_mean_pnl_sol": None,
            "ci95_median_return": None,
            "ci95_win_rate": None,
            "moving_block": {
                "block_size": block_size,
                "resamples": resamples,
                "seed": block_seed,
                "ci95_mean_pnl_sol": None,
                "ci95_median_return": None,
                "ci95_win_rate": None,
            },
            "available": False,
        }
    ordered = sorted(
        rows,
        key=lambda row: (
            int(row.get("entry_decision_ts") or 0),
            str(row.get("decision_key") or ""),
        ),
    )
    pnls = [float(r["pnl_sol"]) for r in ordered]
    rets = [float(r["return_pct"]) for r in ordered]
    try:
        import numpy as np

        pnl_arr = np.asarray(pnls, dtype=np.float64)
        ret_arr = np.asarray(rets, dtype=np.float64)

        rng = np.random.default_rng(seed)
        indices = rng.integers(0, n, size=(resamples, n))
        sampled_pnl = pnl_arr[indices]
        sampled_ret = ret_arr[indices]
        means = sampled_pnl.mean(axis=1)
        medians = np.median(sampled_ret, axis=1)
        win_rates = (sampled_pnl > 0).mean(axis=1)

        block_rng = np.random.default_rng(block_seed)
        n_blocks = math.ceil(n / block_size)
        starts = block_rng.integers(
            0, n - block_size + 1, size=(resamples, n_blocks)
        )
        offsets = np.arange(block_size)
        block_indices = (
            (starts[:, :, None] + offsets[None, None, :])
            .reshape(resamples, n_blocks * block_size)[:, :n]
        )
        block_pnl = pnl_arr[block_indices]
        block_ret = ret_arr[block_indices]
        block_means = block_pnl.mean(axis=1)
        block_medians = np.median(block_ret, axis=1)
        block_win_rates = (block_pnl > 0).mean(axis=1)

        return {
            "resamples": resamples,
            "seed": seed,
            "available": True,
            "ci95_mean_pnl_sol": [
                round(float(np.percentile(means, 2.5)), 9),
                round(float(np.percentile(means, 97.5)), 9),
            ],
            "ci95_median_return": [
                round(float(np.percentile(medians, 2.5)), 9),
                round(float(np.percentile(medians, 97.5)), 9),
            ],
            "ci95_win_rate": [
                round(float(np.percentile(win_rates, 2.5)), 6),
                round(float(np.percentile(win_rates, 97.5)), 6),
            ],
            "moving_block": {
                "block_size": block_size,
                "resamples": resamples,
                "seed": block_seed,
                "ci95_mean_pnl_sol": [
                    round(float(np.percentile(block_means, 2.5)), 9),
                    round(float(np.percentile(block_means, 97.5)), 9),
                ],
                "ci95_median_return": [
                    round(float(np.percentile(block_medians, 2.5)), 9),
                    round(float(np.percentile(block_medians, 97.5)), 9),
                ],
                "ci95_win_rate": [
                    round(float(np.percentile(block_win_rates, 2.5)), 6),
                    round(float(np.percentile(block_win_rates, 97.5)), 6),
                ],
            },
        }
    except ImportError:  # pragma: no cover
        import random

        def sample_indices(rng: random.Random, *, block: int) -> list[int]:
            if block <= 1:
                return [rng.randrange(n) for _ in range(n)]
            result: list[int] = []
            while len(result) < n:
                start = rng.randrange(n - block + 1)
                result.extend(range(start, start + block))
            return result[:n]

        means: list[float] = []
        medians: list[float] = []
        win_rates: list[float] = []
        block_means: list[float] = []
        block_medians: list[float] = []
        block_win_rates: list[float] = []
        rng = random.Random(seed)
        block_rng = random.Random(block_seed)
        for _ in range(resamples):
            iid_idx = sample_indices(rng, block=1)
            sample_pnl = [pnls[i] for i in iid_idx]
            sample_ret = [rets[i] for i in iid_idx]
            means.append(sum(sample_pnl) / n)
            medians.append(statistics.median(sample_ret))
            win_rates.append(sum(1 for p in sample_pnl if p > 0) / n)

            block_idx = sample_indices(block_rng, block=block_size)
            sample_pnl = [pnls[i] for i in block_idx]
            sample_ret = [rets[i] for i in block_idx]
            block_means.append(sum(sample_pnl) / n)
            block_medians.append(statistics.median(sample_ret))
            block_win_rates.append(sum(1 for p in sample_pnl if p > 0) / n)

        return {
            "resamples": resamples,
            "seed": seed,
            "available": True,
            "ci95_mean_pnl_sol": [
                round(_percentile(means, 0.025), 9),
                round(_percentile(means, 0.975), 9),
            ],
            "ci95_median_return": [
                round(_percentile(medians, 0.025), 9),
                round(_percentile(medians, 0.975), 9),
            ],
            "ci95_win_rate": [
                round(_percentile(win_rates, 0.025), 6),
                round(_percentile(win_rates, 0.975), 6),
            ],
            "moving_block": {
                "block_size": block_size,
                "resamples": resamples,
                "seed": block_seed,
                "ci95_mean_pnl_sol": [
                    round(_percentile(block_means, 0.025), 9),
                    round(_percentile(block_means, 0.975), 9),
                ],
                "ci95_median_return": [
                    round(_percentile(block_medians, 0.025), 9),
                    round(_percentile(block_medians, 0.975), 9),
                ],
                "ci95_win_rate": [
                    round(_percentile(block_win_rates, 0.025), 6),
                    round(_percentile(block_win_rates, 0.975), 6),
                ],
            },
        }


def _paired_delta_bootstrap(
    deltas: Sequence[float],
    config: ResearchConfig,
) -> dict[str, Any]:
    """Bootstrap paired per-trade PnL differences (scenario - baseline).

    Reports both the ordinary trade-level bootstrap and a chronological
    moving-block bootstrap, which preserves short-range correlation between
    nearby trades. Both use the same common-trade intersection.
    """
    n = len(deltas)
    block_size = _block_length(n, config)
    seed = int(config.bootstrap_seed)
    block_seed = seed + 1
    resamples = int(max(0, config.bootstrap_resamples))
    empty = {
        "n": n,
        "mean_delta_sol": None,
        "total_delta_sol": None,
        "resamples": resamples,
        "seed": seed,
        "available": False,
        "ci95_mean_delta_sol": None,
        "ci95_total_delta_sol": None,
        "prob_mean_delta_gt_zero": None,
        "moving_block": {
            "block_size": block_size,
            "resamples": resamples,
            "seed": block_seed,
            "ci95_mean_delta_sol": None,
            "ci95_total_delta_sol": None,
            "prob_mean_delta_gt_zero": None,
        },
    }
    if n == 0 or resamples <= 0:
        return empty
    mean_delta = statistics.fmean(deltas)
    total_delta = sum(deltas)
    try:
        import numpy as np

        arr = np.asarray(deltas, dtype=np.float64)
        rng = np.random.default_rng(seed)
        indices = rng.integers(0, n, size=(resamples, n))
        sampled = arr[indices]
        sampled_means = sampled.mean(axis=1)
        sampled_totals = sampled.sum(axis=1)

        block_rng = np.random.default_rng(block_seed)
        n_blocks = math.ceil(n / block_size)
        starts = block_rng.integers(
            0, n - block_size + 1, size=(resamples, n_blocks)
        )
        offsets = np.arange(block_size)
        block_indices = (
            (starts[:, :, None] + offsets[None, None, :])
            .reshape(resamples, n_blocks * block_size)[:, :n]
        )
        block_sampled = arr[block_indices]
        block_means = block_sampled.mean(axis=1)
        block_totals = block_sampled.sum(axis=1)
        return {
            "n": n,
            "mean_delta_sol": round(mean_delta, 9),
            "total_delta_sol": round(total_delta, 9),
            "resamples": resamples,
            "seed": seed,
            "available": True,
            "ci95_mean_delta_sol": [
                round(float(np.percentile(sampled_means, 2.5)), 9),
                round(float(np.percentile(sampled_means, 97.5)), 9),
            ],
            "ci95_total_delta_sol": [
                round(float(np.percentile(sampled_totals, 2.5)), 9),
                round(float(np.percentile(sampled_totals, 97.5)), 9),
            ],
            "prob_mean_delta_gt_zero": round(
                float((sampled_means > 0).mean()), 6
            ),
            "moving_block": {
                "block_size": block_size,
                "resamples": resamples,
                "seed": block_seed,
                "ci95_mean_delta_sol": [
                    round(float(np.percentile(block_means, 2.5)), 9),
                    round(float(np.percentile(block_means, 97.5)), 9),
                ],
                "ci95_total_delta_sol": [
                    round(float(np.percentile(block_totals, 2.5)), 9),
                    round(float(np.percentile(block_totals, 97.5)), 9),
                ],
                "prob_mean_delta_gt_zero": round(
                    float((block_means > 0).mean()), 6
                ),
            },
        }
    except ImportError:  # pragma: no cover
        import random

        def sample_values(
            rng: random.Random, *, block: int
        ) -> tuple[list[float], list[float]]:
            if block <= 1:
                values = [deltas[rng.randrange(n)] for _ in range(n)]
            else:
                values = []
                while len(values) < n:
                    start = rng.randrange(n - block + 1)
                    values.extend(deltas[start : start + block])
                values = values[:n]
            return values, [sum(values) / n, sum(values)]

        rng = random.Random(seed)
        block_rng = random.Random(block_seed)
        paired_means: list[float] = []
        paired_totals: list[float] = []
        block_means: list[float] = []
        block_totals: list[float] = []
        for _ in range(resamples):
            _values, (mean_value, total_value) = sample_values(rng, block=1)
            paired_means.append(mean_value)
            paired_totals.append(total_value)
            _values, (mean_value, total_value) = sample_values(
                block_rng, block=block_size
            )
            block_means.append(mean_value)
            block_totals.append(total_value)
        return {
            "n": n,
            "mean_delta_sol": round(mean_delta, 9),
            "total_delta_sol": round(total_delta, 9),
            "resamples": resamples,
            "seed": seed,
            "available": True,
            "ci95_mean_delta_sol": [
                round(_percentile(paired_means, 0.025), 9),
                round(_percentile(paired_means, 0.975), 9),
            ],
            "ci95_total_delta_sol": [
                round(_percentile(paired_totals, 0.025), 9),
                round(_percentile(paired_totals, 0.975), 9),
            ],
            "prob_mean_delta_gt_zero": round(
                sum(1 for value in paired_means if value > 0) / resamples, 6
            ),
            "moving_block": {
                "block_size": block_size,
                "resamples": resamples,
                "seed": block_seed,
                "ci95_mean_delta_sol": [
                    round(_percentile(block_means, 0.025), 9),
                    round(_percentile(block_means, 0.975), 9),
                ],
                "ci95_total_delta_sol": [
                    round(_percentile(block_totals, 0.025), 9),
                    round(_percentile(block_totals, 0.975), 9),
                ],
                "prob_mean_delta_gt_zero": round(
                    sum(1 for value in block_means if value > 0) / resamples, 6
                ),
            },
        }


def _liquidity_bucket(liquidity: Any) -> str:
    if liquidity is None:
        return "unknown"
    value = float(liquidity)
    if value < 50.0:
        return "<50 SOL"
    if value < 100.0:
        return "50-100 SOL"
    if value < 250.0:
        return "100-250 SOL"
    return ">=250 SOL"


def _first_print_bucket(first_print: Any) -> str:
    if first_print is None:
        return "unknown"
    value = float(first_print)
    if value < 1.0:
        return "0.5-1 SOL"
    if value < 2.0:
        return "1-2 SOL"
    if value < 5.0:
        return "2-5 SOL"
    if value < 10.0:
        return "5-10 SOL"
    return ">=10 SOL"


def _group_breakdown(
    rows: Sequence[dict[str, Any]],
    key_fn: Any,
) -> dict[str, Any]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[str(key_fn(row))].append(row)
    return {
        group: _compact_stats(group_rows)
        for group, group_rows in sorted(groups.items())
    }


def _equity_curve(
    closed_rows: Sequence[dict[str, Any]],
    *,
    starting_sol: float,
    max_points: int,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    ordered = sorted(
        closed_rows,
        key=lambda row: (
            int(row.get("exit_fill_ts") or row.get("exit_decision_ts") or 0),
            str(row.get("decision_key") or ""),
        ),
    )
    balance = float(starting_sol)
    peak = balance
    max_dd_sol = 0.0
    max_dd_pct = 0.0
    points: list[dict[str, Any]] = []
    for idx, row in enumerate(ordered, start=1):
        balance += float(row["pnl_sol"])
        peak = max(peak, balance)
        dd_sol = peak - balance
        dd_pct = dd_sol / peak if peak > 0 else 0.0
        max_dd_sol = max(max_dd_sol, dd_sol)
        max_dd_pct = max(max_dd_pct, dd_pct)
        points.append(
            {
                "trade_index": idx,
                "exit_ts": int(
                    row.get("exit_fill_ts") or row.get("exit_decision_ts") or 0
                ),
                "pnl_sol": round(float(row["pnl_sol"]), 9),
                "balance_sol": round(balance, 9),
                "peak_sol": round(peak, 9),
                "drawdown_sol": round(dd_sol, 9),
                "drawdown_pct": round(dd_pct, 9),
            }
        )
    sampled = points
    if max_points > 0 and len(points) > max_points:
        stride = math.ceil(len(points) / max_points)
        sampled = points[::stride]
        if points and sampled[-1]["trade_index"] != points[-1]["trade_index"]:
            sampled.append(points[-1])
    summary = {
        "starting_balance_sol": round(float(starting_sol), 9),
        "ending_balance_sol": round(balance, 9),
        "total_return_on_starting_pct": (
            round((balance / starting_sol - 1.0) * 100.0, 6)
            if starting_sol > 0
            else None
        ),
        "peak_balance_sol": round(peak, 9),
        "max_drawdown_sol": round(max_dd_sol, 9),
        "max_drawdown_pct": round(max_dd_pct * 100.0, 6),
        "equity_points_total": len(points),
        "equity_points_written": len(sampled),
    }
    return summary, sampled


def compute_scenario_metrics(
    rows: Sequence[dict[str, Any]],
    config: ResearchConfig,
    split_assigner: SplitAssigner,
    *,
    equity_max_rows: int = 500_000,
) -> dict[str, Any]:
    """Compute full metrics for one scenario's trade rows."""
    decisions_total = len(rows)
    entry_filled_rows = [r for r in rows if r.get("entry_filled")]
    exit_attempted_rows = [r for r in rows if r.get("exit_attempted")]
    exit_filled_rows = [r for r in rows if r.get("exit_filled")]
    closed_rows = [
        r for r in rows if r.get("closed") and r.get("pnl_sol") is not None
    ]

    entry_status_counts = Counter(str(r.get("entry_status")) for r in rows)
    exit_status_counts = Counter(str(r.get("exit_status")) for r in rows)
    entry_reject_reasons = Counter(
        str(r.get("entry_reason") or "unspecified")
        for r in rows
        if not r.get("entry_filled")
    )
    exit_reject_reasons = Counter(
        str(r.get("exit_reason") or "unspecified")
        for r in exit_attempted_rows
        if not r.get("exit_filled")
    )

    basic = _compact_stats(closed_rows)
    pnls = [float(r["pnl_sol"]) for r in closed_rows]
    rets = sorted(float(r["return_pct"]) for r in closed_rows)
    n = len(closed_rows)
    equity_summary, equity_points = (
        _equity_curve(
            closed_rows,
            starting_sol=float(config.strategy.starting_sol),
            max_points=max(1, int(config.equity_curve_max_rows)),
        )
        if n
        else (
            {
                "starting_balance_sol": round(float(config.strategy.starting_sol), 9),
                "ending_balance_sol": round(float(config.strategy.starting_sol), 9),
                "total_return_on_starting_pct": 0.0,
                "peak_balance_sol": round(float(config.strategy.starting_sol), 9),
                "max_drawdown_sol": 0.0,
                "max_drawdown_pct": 0.0,
                "equity_points_total": 0,
                "equity_points_written": 0,
            },
            [],
        )
    )

    fee_costs = [float(r.get("fee_cost_sol") or 0.0) for r in closed_rows]
    entry_fees = [float(r.get("entry_fee_sol") or 0.0) for r in closed_rows]
    exit_fees = [float(r.get("exit_fee_sol") or 0.0) for r in closed_rows]
    entry_impacts = [float(r.get("entry_impact_cost_sol") or 0.0) for r in closed_rows]
    exit_impacts = [float(r.get("exit_impact_cost_sol") or 0.0) for r in closed_rows]
    entry_impact_bps = [
        float(r["entry_price_impact_bps"])
        for r in closed_rows
        if r.get("entry_price_impact_bps") is not None
    ]
    exit_impact_bps = [
        float(r["exit_price_impact_bps"])
        for r in closed_rows
        if r.get("exit_price_impact_bps") is not None
    ]

    by_day = _group_breakdown(closed_rows, lambda r: _utc_day(int(r["entry_decision_ts"])))
    by_split: dict[str, Any] = {}
    for split_name in ("train", "validation", "test"):
        split_rows = [
            r
            for r in closed_rows
            if split_assigner.split_for(int(r["entry_decision_ts"])) == split_name
        ]
        by_split[split_name] = _compact_stats(split_rows)
    by_liquidity = _group_breakdown(closed_rows, lambda r: _liquidity_bucket(r.get("liquidity_sol")))
    by_first_print = _group_breakdown(closed_rows, lambda r: _first_print_bucket(r.get("first_print_sol")))

    bundle_deferred_entries = sum(1 for r in rows if r.get("entry_bundle_adjusted"))
    bundle_deferred_exits = sum(1 for r in rows if r.get("exit_bundle_adjusted"))

    return {
        "counts": {
            "decisions_total": decisions_total,
            "entry_filled": len(entry_filled_rows),
            "entry_rejected_or_missing": decisions_total - len(entry_filled_rows),
            "exit_attempted": len(exit_attempted_rows),
            "exit_filled": len(exit_filled_rows),
            "exit_rejected_or_missing": len(exit_attempted_rows) - len(exit_filled_rows),
            "closed": n,
            "unclosed": decisions_total - n,
            "write_offs": sum(1 for r in closed_rows if r.get("exit_status") == "write_off"),
            "entry_status_counts": dict(sorted(entry_status_counts.items())),
            "exit_status_counts": dict(sorted(exit_status_counts.items())),
            "entry_rejection_reasons": dict(sorted(entry_reject_reasons.items())),
            "exit_rejection_reasons": dict(sorted(exit_reject_reasons.items())),
            "bundle_deferred_entries": bundle_deferred_entries,
            "bundle_deferred_exits": bundle_deferred_exits,
        },
        "closed": n,
        "pnl_sol": basic["pnl_sol"],
        "mean_pnl_sol": basic["mean_pnl_sol"],
        "mean_return": basic["mean_return"],
        "median_return": basic["median_return"],
        "win_rate": basic["win_rate"],
        "profit_factor": basic["profit_factor"],
        "sum_returns": round(sum(rets), 9) if rets else 0.0,
        "p10_return": round(_quantile(rets, 0.10), 9) if rets else None,
        "p90_return": round(_quantile(rets, 0.90), 9) if rets else None,
        "tail_le_minus_40pct": (
            round(sum(1 for r in rets if r <= -0.40) / n, 6) if n else None
        ),
        "tail_le_minus_60pct": (
            round(sum(1 for r in rets if r <= -0.60) / n, 6) if n else None
        ),
        "tail_le_minus_99pct": (
            round(sum(1 for r in rets if r <= -0.99) / n, 6) if n else None
        ),
        "wins": sum(1 for p in pnls if p > 0),
        "losses": sum(1 for p in pnls if p < 0),
        "costs": {
            "total_fee_cost_sol": round(sum(fee_costs), 9),
            "avg_fee_cost_sol": round(sum(fee_costs) / n, 9) if n else None,
            "avg_entry_fee_sol": round(sum(entry_fees) / n, 9) if n else None,
            "avg_exit_fee_sol": round(sum(exit_fees) / n, 9) if n else None,
            "total_entry_impact_cost_sol": round(sum(entry_impacts), 9),
            "total_exit_impact_cost_sol": round(sum(exit_impacts), 9),
            "total_impact_cost_sol": round(sum(entry_impacts) + sum(exit_impacts), 9),
            "avg_impact_cost_sol": (
                round((sum(entry_impacts) + sum(exit_impacts)) / n, 9) if n else None
            ),
            "avg_entry_price_impact_bps": (
                round(sum(entry_impact_bps) / len(entry_impact_bps), 6)
                if entry_impact_bps
                else None
            ),
            "avg_exit_price_impact_bps": (
                round(sum(exit_impact_bps) / len(exit_impact_bps), 6)
                if exit_impact_bps
                else None
            ),
            "total_overlay_fee_cost_sol": round(
                sum(float(r.get("overlay_fee_cost_sol") or 0.0) for r in closed_rows), 9
            ),
        },
        "equity": equity_summary,
        "equity_curve": equity_points,
        "bootstrap": _bootstrap_ci(closed_rows, config),
        "breakdowns": {
            "by_day": by_day,
            "by_split": by_split,
            "by_liquidity_regime": by_liquidity,
            "by_first_print_regime": by_first_print,
        },
    }


def _split_common_subset(
    scenario_closed: dict[str, dict[str, Any]],
    reference_closed: dict[str, dict[str, Any]],
    keys: Sequence[str],
    *,
    config: ResearchConfig,
) -> dict[str, Any]:
    scenario_rows = [scenario_closed[key] for key in keys]
    reference_rows = [reference_closed[key] for key in keys]
    deltas = [
        float(scenario_closed[key]["pnl_sol"]) - float(reference_closed[key]["pnl_sol"])
        for key in keys
    ]
    scenario_stats = _compact_stats(scenario_rows)
    reference_stats = _compact_stats(reference_rows)
    return {
        "n": len(keys),
        "scenario_pnl_sol": scenario_stats["pnl_sol"],
        "reference_pnl_sol": reference_stats["pnl_sol"],
        "delta_pnl_sol": round(
            scenario_stats["pnl_sol"] - reference_stats["pnl_sol"], 9
        ),
        "delta_mean_pnl_sol": (
            round(statistics.fmean(deltas), 9) if deltas else None
        ),
        "better_trades": sum(1 for d in deltas if d > 0),
        "worse_trades": sum(1 for d in deltas if d < 0),
        "tied_trades": sum(1 for d in deltas if d == 0),
        "paired_bootstrap": _paired_delta_bootstrap(deltas, config),
    }


def compute_common_subset(
    rows: Sequence[dict[str, Any]],
    reference_rows: Sequence[dict[str, Any]],
    *,
    scenario_name: str,
    reference_name: str,
    config: ResearchConfig | None = None,
    split_assigner: SplitAssigner | None = None,
) -> dict[str, Any]:
    """Compare scenario vs reference on the intersection of closed decision keys.

    When ``config`` is supplied, adds a paired bootstrap of the per-trade PnL
    difference (scenario minus reference) and, when ``split_assigner`` is also
    supplied, a per-split paired breakdown. The paired interval answers whether
    the scenario improves on the baseline; the absolute scenario CI in
    ``compute_scenario_metrics`` answers a different question.
    """
    scenario_closed = {
        str(r["decision_key"]): r
        for r in rows
        if r.get("closed") and r.get("pnl_sol") is not None
    }
    reference_closed = {
        str(r["decision_key"]): r
        for r in reference_rows
        if r.get("closed") and r.get("pnl_sol") is not None
    }

    def chronological_key(key: str) -> tuple[int, str]:
        row = scenario_closed[key]
        return (int(row.get("entry_decision_ts") or 0), key)

    common_keys = sorted(
        set(scenario_closed) & set(reference_closed), key=chronological_key
    )
    scenario_common = [scenario_closed[key] for key in common_keys]
    reference_common = [reference_closed[key] for key in common_keys]
    deltas = [
        float(scenario_closed[key]["pnl_sol"]) - float(reference_closed[key]["pnl_sol"])
        for key in common_keys
    ]
    ret_deltas = [
        float(scenario_closed[key]["return_pct"])
        - float(reference_closed[key]["return_pct"])
        for key in common_keys
    ]
    scenario_stats = _compact_stats(scenario_common)
    reference_stats = _compact_stats(reference_common)
    scenario_only = sorted(set(scenario_closed) - set(reference_closed))
    reference_only = sorted(set(reference_closed) - set(scenario_closed))
    split_breakdown: dict[str, Any] | None = None
    if config is not None and split_assigner is not None:
        split_breakdown = {}
        for split_name in ("train", "validation", "test"):
            split_keys = [
                key
                for key in common_keys
                if split_assigner.split_for(
                    int(scenario_closed[key].get("entry_decision_ts") or 0)
                )
                == split_name
            ]
            split_breakdown[split_name] = _split_common_subset(
                scenario_closed, reference_closed, split_keys, config=config
            )
    return {
        "scenario": scenario_name,
        "reference": reference_name,
        "common_closed_trades": len(common_keys),
        "scenario_only_closed_count": len(scenario_only),
        "reference_only_closed_count": len(reference_only),
        "scenario_only_closed_keys_sample": scenario_only[:20],
        "reference_only_closed_keys_sample": reference_only[:20],
        "scenario_common_metrics": scenario_stats,
        "reference_common_metrics": reference_stats,
        "delta_pnl_sol": round(
            scenario_stats["pnl_sol"] - reference_stats["pnl_sol"], 9
        ),
        "delta_mean_pnl_sol": (
            round(statistics.fmean(deltas), 9) if deltas else None
        ),
        "mean_return_delta": (
            round(statistics.fmean(ret_deltas), 9) if ret_deltas else None
        ),
        "median_return_delta": (
            round(statistics.median(ret_deltas), 9) if ret_deltas else None
        ),
        "better_trades": sum(1 for d in deltas if d > 0),
        "worse_trades": sum(1 for d in deltas if d < 0),
        "tied_trades": sum(1 for d in deltas if d == 0),
        "paired_bootstrap": (
            _paired_delta_bootstrap(deltas, config)
            if config is not None
            else None
        ),
        "split_breakdown": split_breakdown,
    }


FAILED_EXIT_SELECTION_POLICY = (
    "a filled entry without a filled exit is conservatively valued at "
    "-notional_sol (assumed total loss of the modeled position); a missing or "
    "unfilled entry is valued at 0.0 (no position taken)"
)


def _selection_value(
    row: dict[str, Any] | None,
    config: ResearchConfig,
) -> tuple[float, str]:
    if row is None or not row.get("entry_filled"):
        return 0.0, "no_entry"
    if row.get("closed") and row.get("pnl_sol") is not None:
        return float(row["pnl_sol"]), "closed"
    return -float(config.strategy.notional_sol), "failed_exit_conservative_loss"


def _split_row_map(
    rows: Sequence[dict[str, Any]],
    split_assigner: SplitAssigner,
    split: str,
) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        timestamp = row.get("entry_decision_ts")
        if timestamp is None:
            continue
        if split_assigner.split_for(int(timestamp)) != split:
            continue
        result[str(row["decision_key"])] = row
    return result


def validation_decision_keys(
    reference_rows: Sequence[dict[str, Any]],
    split_assigner: SplitAssigner,
    *,
    split: str = "validation",
) -> list[str]:
    """Return the fixed validation decision-key set used for selection.

    The set is the chronological validation decision-key set of the zero-delay
    direct-pool reference scenario. Every candidate is scored on exactly these
    decisions; candidate-specific closed subsets never define the set.
    """
    timestamps: dict[str, int] = {}
    for row in reference_rows:
        timestamp = row.get("entry_decision_ts")
        if timestamp is None:
            continue
        if split_assigner.split_for(int(timestamp)) != split:
            continue
        timestamps[str(row["decision_key"])] = int(timestamp)
    return sorted(timestamps, key=lambda key: (timestamps[key], key))


def compute_fixed_set_selection_metrics(
    rows: Sequence[dict[str, Any]],
    reference_rows: Sequence[dict[str, Any]],
    *,
    scenario_name: str,
    reference_name: str,
    config: ResearchConfig,
    split_assigner: SplitAssigner,
    fixed_keys: Sequence[str] | None = None,
    split: str = "validation",
) -> dict[str, Any]:
    """Compare one candidate to the baseline on a fixed validation set.

    Every key in ``fixed_keys`` contributes exactly one observation for both
    candidate and baseline. Closed trades use their modeled ``pnl_sol``;
    filled entries without a filled exit are conservatively assigned
    ``-notional_sol``; missing or unfilled entries contribute zero. Coverage is
    explicit so a candidate cannot win by dropping baseline entries or by
    leaving entries unexited.
    """
    candidate_map = _split_row_map(rows, split_assigner, split)
    reference_map = _split_row_map(reference_rows, split_assigner, split)
    if fixed_keys is None:
        keys = sorted(
            reference_map,
            key=lambda key: (
                int(reference_map[key].get("entry_decision_ts") or 0),
                key,
            ),
        )
    else:
        keys = list(fixed_keys)

    candidate_pnls: list[float] = []
    reference_pnls: list[float] = []
    deltas: list[float] = []
    candidate_entries = 0
    candidate_exits = 0
    candidate_closed = 0
    candidate_failed_exits = 0
    candidate_no_entry = 0
    reference_entries = 0
    candidate_entries_among_reference_entries = 0
    for key in keys:
        candidate_row = candidate_map.get(key)
        reference_row = reference_map.get(key)
        candidate_value, candidate_state = _selection_value(candidate_row, config)
        reference_value, reference_state = _selection_value(reference_row, config)
        candidate_pnls.append(candidate_value)
        reference_pnls.append(reference_value)
        deltas.append(candidate_value - reference_value)
        candidate_entered = candidate_state != "no_entry"
        reference_entered = reference_state != "no_entry"
        if candidate_entered:
            candidate_entries += 1
            if candidate_row is not None and candidate_row.get("exit_filled"):
                candidate_exits += 1
            if candidate_state == "closed":
                candidate_closed += 1
            elif candidate_state == "failed_exit_conservative_loss":
                candidate_failed_exits += 1
        else:
            candidate_no_entry += 1
        if reference_entered:
            reference_entries += 1
            if candidate_entered:
                candidate_entries_among_reference_entries += 1

    fixed_count = len(keys)
    entry_coverage = (
        candidate_entries_among_reference_entries / reference_entries
        if reference_entries
        else 0.0
    )
    exit_coverage = candidate_exits / candidate_entries if candidate_entries else 0.0
    delta_total = sum(deltas)
    better = sum(1 for delta in deltas if delta > 0)
    worse = sum(1 for delta in deltas if delta < 0)
    tied = sum(1 for delta in deltas if delta == 0)
    return {
        "scenario": scenario_name,
        "reference": reference_name,
        "split": split,
        "failed_exit_policy": FAILED_EXIT_SELECTION_POLICY,
        "failed_exit_loss_sol": -float(config.strategy.notional_sol),
        "fixed_validation_decisions": fixed_count,
        "candidate_validation_entry_count": candidate_entries,
        "candidate_validation_exit_filled_count": candidate_exits,
        "candidate_validation_closed_count": candidate_closed,
        "candidate_validation_failed_exit_count": candidate_failed_exits,
        "candidate_validation_no_entry_count": candidate_no_entry,
        "reference_validation_entry_count": reference_entries,
        "entry_coverage": round(entry_coverage, 9),
        "exit_coverage": round(exit_coverage, 9),
        "candidate_pnl_conservative_sol": round(sum(candidate_pnls), 9),
        "reference_pnl_conservative_sol": round(sum(reference_pnls), 9),
        "delta_total_conservative_sol": round(delta_total, 9),
        "delta_mean_conservative_sol": (
            round(delta_total / fixed_count, 9) if fixed_count else None
        ),
        "better_trades": better,
        "worse_trades": worse,
        "tied_trades": tied,
    }


def compute_adverse_cases(
    rows: Sequence[dict[str, Any]],
    reference_rows: Sequence[dict[str, Any]],
    *,
    limit: int = 100,
    reference_name: str = "direct_e0_x0_h30s",
) -> list[dict[str, Any]]:
    """Worst common-trade PnL deteriorations vs the reference scenario."""
    scenario_closed = {
        str(r["decision_key"]): r
        for r in rows
        if r.get("closed") and r.get("pnl_sol") is not None
    }
    reference_closed = {
        str(r["decision_key"]): r
        for r in reference_rows
        if r.get("closed") and r.get("pnl_sol") is not None
    }
    cases: list[tuple[float, dict[str, Any]]] = []
    for key in set(scenario_closed) & set(reference_closed):
        scenario = scenario_closed[key]
        base = reference_closed[key]
        delta = float(scenario["pnl_sol"]) - float(base["pnl_sol"])
        if delta >= 0:
            continue
        base_entry_px = base.get("entry_px")
        scenario_entry_px = scenario.get("entry_px")
        entry_price_change_pct: float | None = None
        if (
            base_entry_px is not None
            and scenario_entry_px is not None
            and float(base_entry_px) > 0
        ):
            entry_price_change_pct = (
                float(scenario_entry_px) / float(base_entry_px) - 1.0
            ) * 100.0
        case = {
            "scenario": scenario.get("scenario"),
            "reference_scenario": reference_name,
            "stage": scenario.get("stage"),
            "decision_key": key,
            "mint": scenario.get("mint"),
            "pool": scenario.get("pool"),
            "decision_ts": scenario.get("entry_decision_ts"),
            "decision_delay_ms": scenario.get("decision_delay_ms"),
            "base_entry_fill_ts": base.get("entry_fill_ts"),
            "scenario_entry_fill_ts": scenario.get("entry_fill_ts"),
            "entry_fill_delta_ms": (
                int(scenario.get("entry_fill_ts") or 0)
                - int(base.get("entry_fill_ts") or 0)
            ),
            "base_entry_px": base_entry_px,
            "scenario_entry_px": scenario_entry_px,
            "entry_price_change_pct": (
                round(entry_price_change_pct, 6)
                if entry_price_change_pct is not None
                else None
            ),
            "base_exit_fill_ts": base.get("exit_fill_ts"),
            "scenario_exit_fill_ts": scenario.get("exit_fill_ts"),
            "base_pnl_sol": base.get("pnl_sol"),
            "scenario_pnl_sol": scenario.get("pnl_sol"),
            "delta_pnl_sol": round(delta, 9),
            "base_return_pct": base.get("return_pct"),
            "scenario_return_pct": scenario.get("return_pct"),
            "entry_bundle_deferral_ms": scenario.get("entry_bundle_deferral_ms"),
            "exit_bundle_deferral_ms": scenario.get("exit_bundle_deferral_ms"),
            "scenario_entry_status": scenario.get("entry_status"),
            "scenario_exit_status": scenario.get("exit_status"),
        }
        cases.append((delta, case))
    if limit <= 0:
        return []
    worst = heapq.nsmallest(limit, cases, key=lambda item: item[0])
    return [case for _, case in worst]


def rejection_examples(
    rows: Sequence[dict[str, Any]],
    *,
    limit: int = 20,
) -> list[dict[str, Any]]:
    examples: list[dict[str, Any]] = []
    for row in rows:
        if row.get("closed"):
            continue
        examples.append(
            {
                "decision_key": row.get("decision_key"),
                "mint": row.get("mint"),
                "pool_id": row.get("pool_id"),
                "entry_decision_ts": row.get("entry_decision_ts"),
                "entry_target_ts": row.get("entry_target_ts"),
                "entry_fill_ts": row.get("entry_fill_ts"),
                "exit_decision_ts": row.get("exit_decision_ts"),
                "exit_target_ts": row.get("exit_target_ts"),
                "exit_fill_ts": row.get("exit_fill_ts"),
                "entry_status": row.get("entry_status"),
                "entry_reason": row.get("entry_reason"),
                "exit_status": row.get("exit_status"),
                "exit_reason": row.get("exit_reason"),
                "entry_bundle_deferral_ms": row.get("entry_bundle_deferral_ms"),
                "exit_bundle_deferral_ms": row.get("exit_bundle_deferral_ms"),
            }
        )
        if len(examples) >= limit:
            break
    return examples


__all__ = [
    "FAILED_EXIT_SELECTION_POLICY",
    "SplitAssigner",
    "build_split_assigner",
    "compute_scenario_metrics",
    "compute_common_subset",
    "validation_decision_keys",
    "compute_fixed_set_selection_metrics",
    "compute_adverse_cases",
    "rejection_examples",
]
