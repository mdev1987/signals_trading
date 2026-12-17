#!/usr/bin/env python3
"""Sequential statistic and day/regime-blocked uncertainty for a paper sample.

This is reporting infrastructure, not a promotion rule. The minimum meaningful
effect (MME) must be supplied explicitly from a pre-registered criterion; it is
never inferred from the sample mean. Trade rows are resampled by whole
day/regime blocks so launches on the same day/regime are not treated as
independent observations.

Outputs:

* n, mean PnL, day/regime blocks;
* block-bootstrap standard error and 90 % / 95 % confidence intervals (fixed
  seed, deterministic);
* sequential z statistic against the pre-registered MME, with an
  O'Brien-Fleming-style alpha-spending boundary at the current information
  fraction ``n / planned_n``;
* an explicit interpretation string: a checkpoint is keep/stop, not an edge
  declaration, and shadow/dependent variants cannot be promoted from in-sample
  PF.

If there are fewer than two blocks the between-block variance is not
identifiable; the sequential statistic is withheld and the result is flagged
``blocked_uncertainty_valid: false`` rather than silently falling back to
independent-trade errors.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence


def _float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return out if math.isfinite(out) else None


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not path.exists():
        return rows
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                rows.append(row)
    return rows


def _day(row: dict[str, Any]) -> str:
    for key in ("exit_ts", "entry_ts"):
        value = row.get(key)
        if value is None or isinstance(value, bool):
            continue
        try:
            ts = int(value)
        except (TypeError, ValueError, OverflowError):
            continue
        if ts > 10_000_000_000:
            ts = ts / 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc).strftime(
                "%Y-%m-%d"
            )
        except (OverflowError, OSError, ValueError):
            continue
    return "unknown"


def block_id(row: dict[str, Any], mode: str = "day") -> str:
    if mode == "day":
        return _day(row)
    if mode == "regime":
        value = row.get("regime", row.get("block"))
        return str(value) if value not in (None, "") else "unknown"
    if mode == "day_regime":
        value = row.get("regime", row.get("block"))
        regime = str(value) if value not in (None, "") else "unknown"
        return f"{_day(row)}|{regime}"
    raise ValueError(f"unknown block mode: {mode}")


def _quantile(ordered: Sequence[float], q: float) -> float:
    if not ordered:
        raise ValueError("empty sample")
    if len(ordered) == 1:
        return ordered[0]
    pos = (len(ordered) - 1) * q
    lower = int(math.floor(pos))
    upper = int(math.ceil(pos))
    if lower == upper:
        return ordered[lower]
    weight = pos - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def block_bootstrap(
    pnls_by_block: dict[str, list[float]],
    *,
    resamples: int = 10_000,
    seed: int = 20_261_217,
) -> dict[str, Any]:
    """Resample whole blocks with replacement and report mean PnL uncertainty."""
    blocks = [
        (sum(values), len(values))
        for _, values in sorted(pnls_by_block.items())
        if values
    ]
    block_count = len(blocks)
    if block_count < 2:
        return {
            "valid": False,
            "block_count": block_count,
            "reason": "fewer_than_two_blocks",
        }
    rng = random.Random(seed)
    means: list[float] = []
    totals: list[float] = []
    for _ in range(resamples):
        total = 0.0
        count = 0
        for _ in range(block_count):
            block_sum, block_n = blocks[rng.randrange(block_count)]
            total += block_sum
            count += block_n
        totals.append(total)
        means.append(total / count)
    mean_of_means = statistics.mean(means)
    se = statistics.stdev(means) if len(means) > 1 else None
    ordered_means = sorted(means)
    ordered_totals = sorted(totals)
    return {
        "valid": True,
        "block_count": block_count,
        "resamples": resamples,
        "seed": seed,
        "mean_bootstrap": mean_of_means,
        "se": se,
        "mean_ci90": [
            _quantile(ordered_means, 0.05),
            _quantile(ordered_means, 0.95),
        ],
        "mean_ci95": [
            _quantile(ordered_means, 0.025),
            _quantile(ordered_means, 0.975),
        ],
        "total_ci90": [
            _quantile(ordered_totals, 0.05),
            _quantile(ordered_totals, 0.95),
        ],
    }


MIN_RELIABLE_BLOCKS = 10


def plan_sample_size(
    *,
    sigma_sol: float,
    mme_sol: float,
    alpha: float = 0.05,
    power: float = 0.80,
    sides: int = 1,
    design_effect: float = 1.0,
) -> dict[str, Any]:
    """Planned sample size for a pre-registered mean-effect test.

    Uses the normal-approximation planning formula
    ``n0 = ((z_crit + z_power) * sigma / delta) ** 2`` for independent
    trades. ``design_effect >= 1`` inflates ``n0`` for dependence between
    trades (variance inflation relative to independent trades); for clustered
    blocks that is ``1 + (m - 1) * ICC`` for average block size ``m``.
    The simple approximation ``(2 * sigma / delta) ** 2`` is reported beside
    it for reference but is not used as the plan.

    All inputs are pre-registered assumptions. Nothing is estimated from the
    observed sample mean.
    """
    for name, value in (
        ("sigma_sol", sigma_sol),
        ("mme_sol", mme_sol),
        ("design_effect", design_effect),
    ):
        if value is None or not math.isfinite(float(value)):
            raise ValueError(f"{name} must be a finite number")
    sigma = float(sigma_sol)
    delta = abs(float(mme_sol))
    if sigma <= 0.0:
        raise ValueError("sigma_sol must be positive")
    if delta <= 0.0:
        raise ValueError("mme_sol must be non-zero")
    if not 0.0 < alpha < 0.5:
        raise ValueError("alpha must be in (0, 0.5)")
    if not 0.0 < power < 1.0:
        raise ValueError("power must be in (0, 1)")
    if sides not in (1, 2):
        raise ValueError("sides must be 1 or 2")
    if float(design_effect) < 1.0:
        raise ValueError("design_effect must be >= 1")
    normal = statistics.NormalDist()
    z_alpha = normal.inv_cdf(1.0 - (alpha / sides))
    z_power = normal.inv_cdf(power)
    base = ((z_alpha + z_power) * sigma / delta) ** 2
    base_n = max(2, int(math.ceil(base)))
    planned_n = max(2, int(math.ceil(base * float(design_effect))))
    simple = (2.0 * sigma / delta) ** 2
    return {
        "record_kind": "pre_registration_sample_size_plan",
        "sigma_sol": sigma,
        "minimum_meaningful_effect_sol": delta,
        "alpha": alpha,
        "power": power,
        "sides": sides,
        "z_alpha": z_alpha,
        "z_power": z_power,
        "design_effect": float(design_effect),
        "independent_n": base_n,
        "planned_n": planned_n,
        "simple_approx_n": simple,
        "formula": "planned_n = ceil(design_effect * ((z_alpha + z_power) * sigma / delta)^2)",
        "dependence_adjustment": (
            "design_effect inflates independent n for trade dependence; "
            "for equal-size blocks use 1 + (block_size - 1) * ICC"
        ),
        "uses_observed_sample_mean": False,
        "pre_registered_inputs_required": True,
        "caveat": (
            "Planning approximation only: sigma, MME and design effect must "
            "be specified before observing the variant. It does not replace "
            "blocked sequential monitoring or prove executable profitability."
        ),
    }


def evaluate_sequential(
    trades: Sequence[dict[str, Any]],
    *,
    mme_sol: float,
    planned_n: int,
    alpha: float = 0.05,
    block_mode: str = "day",
    resamples: int = 10_000,
    seed: int = 20_261_217,
) -> dict[str, Any]:
    if mme_sol is None or not math.isfinite(float(mme_sol)):
        raise ValueError("mme_sol must be an explicit pre-registered number")
    if planned_n is None or int(planned_n) <= 0:
        raise ValueError("planned_n must be a positive integer")
    if not 0.0 < alpha < 0.5:
        raise ValueError("alpha must be in (0, 0.5)")

    pnls: list[float] = []
    by_block: dict[str, list[float]] = defaultdict(list)
    for row in trades:
        pnl = _float(row.get("pnl_sol"))
        if pnl is None:
            continue
        pnls.append(pnl)
        by_block[block_id(row, block_mode)].append(pnl)
    if not pnls:
        raise ValueError("no trades with pnl_sol")

    n = len(pnls)
    mean = statistics.mean(pnls)
    bootstrap = block_bootstrap(by_block, resamples=resamples, seed=seed)
    valid = bool(bootstrap.get("valid"))
    se = _float(bootstrap.get("se")) if valid else None
    z_alpha = statistics.NormalDist().inv_cdf(1.0 - alpha)
    info_fraction = min(n / float(planned_n), 1.0)
    boundary = (
        z_alpha / math.sqrt(info_fraction) if info_fraction > 0 else None
    )

    z_vs_mme: float | None = None
    z_vs_zero: float | None = None
    nominal_p: float | None = None
    crossed: bool | None = None
    status: str
    if not valid:
        status = "insufficient_blocks_no_sequential_estimate"
        sequential = {
            "status": status,
            "z_vs_mme": None,
            "z_vs_zero": None,
            "nominal_one_sided_p_vs_mme": None,
            "crossed": None,
        }
    elif se is None or se <= 0:
        status = "zero_blocked_se_no_sequential_estimate"
        sequential = {
            "status": status,
            "z_vs_mme": None,
            "z_vs_zero": None,
            "nominal_one_sided_p_vs_mme": None,
            "crossed": None,
        }
    else:
        z_vs_mme = (mean - float(mme_sol)) / se
        z_vs_zero = mean / se
        nominal_p = 1.0 - statistics.NormalDist().cdf(z_vs_mme)
        crossed = z_vs_mme >= boundary
        if crossed:
            status = (
                "sequential_boundary_crossed_above_mme_interim"
                if n < planned_n
                else "sequential_boundary_crossed_above_mme_at_plan"
            )
        else:
            status = (
                "not_crossed_interim" if n < planned_n else "not_crossed_at_plan"
            )
        sequential = {
            "status": status,
            "z_vs_mme": z_vs_mme,
            "z_vs_zero": z_vs_zero,
            "nominal_one_sided_p_vs_mme": nominal_p,
            "crossed": crossed,
        }

    blocks = [
        {
            "block": key,
            "n": len(values),
            "pnl_sol": sum(values),
            "mean_sol": statistics.mean(values),
        }
        for key, values in sorted(by_block.items())
    ]
    block_count = len(by_block)
    preliminary = 2 <= block_count < MIN_RELIABLE_BLOCKS
    if block_count < 2:
        inferential_quality = "insufficient_blocks"
    elif preliminary:
        inferential_quality = "preliminary_low_block_count"
    else:
        inferential_quality = "adequate_block_count"
    bootstrap = {
        **bootstrap,
        "minimum_reliable_blocks": MIN_RELIABLE_BLOCKS,
        "preliminary": preliminary,
        "reliable_for_consequential_decisions": (
            valid and block_count >= MIN_RELIABLE_BLOCKS
        ),
    }
    return {
        "record_kind": "sequential_power_report",
        "minimum_meaningful_effect_sol": float(mme_sol),
        "mme_source": "explicit_pre_registered_argument",
        "mme_taken_from_in_sample_mean": False,
        "planned_n": int(planned_n),
        "n": n,
        "information_fraction": info_fraction,
        "alpha_one_sided": alpha,
        "block_mode": block_mode,
        "blocks": blocks,
        "block_count": block_count,
        "minimum_reliable_blocks": MIN_RELIABLE_BLOCKS,
        "blocked_inference_quality": inferential_quality,
        "blocked_uncertainty_preliminary": preliminary,
        "blocked_uncertainty_reliable_for_consequential_decisions": (
            valid and block_count >= MIN_RELIABLE_BLOCKS
        ),
        "sample": {
            "pnl_sol": sum(pnls),
            "mean_sol": mean,
            "median_sol": statistics.median(pnls),
            "stdev_sol": statistics.stdev(pnls) if n > 1 else None,
            "naive_se_mean_sol": (
                statistics.stdev(pnls) / math.sqrt(n) if n > 1 else None
            ),
        },
        "blocked_uncertainty": bootstrap,
        "blocked_uncertainty_valid": valid,
        "sequential": {
            **sequential,
            "alpha_spending": (
                "obrien_fleming_shaped_monitoring_boundary_not_exact"
            ),
            "z_alpha": z_alpha,
            "boundary_at_information_fraction": boundary,
            "information_fraction": info_fraction,
            "exact_type_i_error_control": False,
            "preliminary": preliminary,
            "consequential_decision_eligible": (
                valid and block_count >= MIN_RELIABLE_BLOCKS
            ),
            "minimum_reliable_blocks": MIN_RELIABLE_BLOCKS,
            "boundary_caveat": (
                "The boundary z_alpha / sqrt(min(n/planned_n, 1)) is an "
                "OBF-shaped monitoring threshold, not an exact group-sequential "
                "critical value: the block-bootstrap SE is not a Brownian "
                "canonical process and repeated looks are dependent. Use it as "
                "monitoring evidence only."
            ),
        },
        "interpretation": (
            "Sequential statistic and day/regime-blocked uncertainty are "
            "monitoring evidence only. The MME is pre-registered, not selected "
            "from the sample mean. The sequential boundary is OBF-shaped and "
            "does not claim exact family-wise error control under block "
            "bootstrap/dependent looks. Fewer than "
            f"{MIN_RELIABLE_BLOCKS} blocks is preliminary and not reliable for "
            "consequential decisions; two blocks only identify a between-block "
            "variance, not stable cluster-bootstrap inference. A 300-close "
            "checkpoint is keep/stop, not an edge declaration; "
            "shadow/dependent variants are not independent samples and are "
            "never promoted from in-sample PF."
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path)
    parser.add_argument("--trades", type=Path)
    parser.add_argument(
        "--mme-sol",
        type=float,
        required=True,
        help="pre-registered minimum meaningful mean PnL per trade in SOL",
    )
    parser.add_argument("--planned-n", type=int, default=300)
    parser.add_argument("--alpha", type=float, default=0.05)
    parser.add_argument(
        "--block-key",
        choices=("day", "regime", "day_regime"),
        default="day",
    )
    parser.add_argument("--resamples", type=int, default=10_000)
    parser.add_argument("--seed", type=int, default=20_261_217)
    parser.add_argument(
        "--plan-sigma-sol",
        type=float,
        default=None,
        help=(
            "run the pre-registration sample-size planner with this "
            "pre-registered trade-level standard deviation"
        ),
    )
    parser.add_argument("--plan-power", type=float, default=0.80)
    parser.add_argument("--plan-sides", type=int, choices=(1, 2), default=1)
    parser.add_argument("--plan-design-effect", type=float, default=1.0)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    if args.plan_sigma_sol is not None:
        try:
            plan = plan_sample_size(
                sigma_sol=args.plan_sigma_sol,
                mme_sol=args.mme_sol,
                alpha=args.alpha,
                power=args.plan_power,
                sides=args.plan_sides,
                design_effect=args.plan_design_effect,
            )
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(plan, indent=2, sort_keys=True))
        else:
            print(
                f"planned_n={plan['planned_n']} "
                f"(independent={plan['independent_n']}, "
                f"design_effect={plan['design_effect']}, "
                f"power={plan['power']}, sides={plan['sides']})"
            )
            print("formula:", plan["formula"])
            print("caveat:", plan["caveat"])
        return 0

    trades_path = args.trades
    if trades_path is None:
        if args.run_dir is None:
            parser.error("--run-dir or --trades is required")
        trades_path = args.run_dir / "trades.jsonl"
    if not trades_path.is_file():
        parser.error(f"trades file not found: {trades_path}")
    trades = read_jsonl(trades_path)
    try:
        result = evaluate_sequential(
            trades,
            mme_sol=args.mme_sol,
            planned_n=args.planned_n,
            alpha=args.alpha,
            block_mode=args.block_key,
            resamples=args.resamples,
            seed=args.seed,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    seq = result["sequential"]
    unc = result["blocked_uncertainty"]
    print(
        f"n={result['n']} planned_n={result['planned_n']} "
        f"mean={result['sample']['mean_sol']:+.6f} SOL "
        f"mme={result['minimum_meaningful_effect_sol']:+.6f} SOL"
    )
    print(
        f"blocks={result['block_count']} ({result['block_mode']}) "
        f"valid={result['blocked_uncertainty_valid']}"
    )
    print(
        f"blocked_quality={result['blocked_inference_quality']} "
        f"preliminary={result['blocked_uncertainty_preliminary']} "
        f"min_reliable_blocks={result['minimum_reliable_blocks']}"
    )
    if result["blocked_uncertainty_valid"]:
        print(
            f"blocked se={unc['se']:.6f} mean_ci90={unc['mean_ci90']} "
            f"mean_ci95={unc['mean_ci95']}"
        )
    print(
        f"sequential status={seq['status']} z_vs_mme={seq['z_vs_mme']} "
        f"boundary={seq['boundary_at_information_fraction']}"
    )
    print("interpretation:", result["interpretation"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
