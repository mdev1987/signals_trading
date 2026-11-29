#!/usr/bin/env python3
"""L1 counterfactual: ``entry + 2 s`` vs ``entry + 15 s`` first probe.

Implements the pre-registration in ``docs/ENTRY2S_LANE.md`` (L1) as a
**replay counterfactual**, because the +2 s arm was never deployed and the
running guard lane must stay untouched. Read-only. Nothing is shipped.

What it measures
----------------
For every mint in the cohort it reconstructs, from the streamed PumpAPI replay,
the pool reserves at two probe times (``entry + 2 s`` and ``entry + 15 s``) and
asks the reference fill model (``paper_bot.pool_health.sell_quote_sol``) what a
**full-position sell** would return at that instant.

* **Primary (paired, same mints):** already-unsellable-at-first-probe rate, under
  two readings (see ``primary`` in the report):
  - measured: a *dust* quote (proceeds < 1 % of entry cost) is unsellable;
  - strict: a missing replay quote is also unsellable (the literal "no route").
  +2 s vs +15 s is compared on both.
* **Secondary:** full-horizon net-of-fee mean return, catastrophic rate
  (``return_pct <= -90 %``), Wilson intervals, day-split, mint-split,
  concentration.

The counterfactual is deliberately narrow: a probe only *acts* when the position
is already unsellable, in which case it exits at the probe instead of riding to
zero; a missing quote is kept as the recorded outcome (it is a coverage gap, not
proof the pool was empty). Otherwise the recorded outcome is kept, so the
comparison isolates the probe and changes nothing else. The deployed cost model is applied
unchanged (``1.25 %/side``) so the numbers are comparable with the lane.

Validation: the replay-reconstructed +15 s sell is compared with the Jupiter
quote the lane actually recorded at its first probe. If the two disagree, the
+2 s reconstruction cannot be trusted and the run says so.

Run
---
    env PYTHONPATH=src .venv/bin/python src/first_probe_counterfactual.py --json

Streaming rules are inherited from ``counterfactual_replay.iter_hour``: one
hour at a time, streamed, nothing persisted.
"""

from __future__ import annotations

import argparse
import glob
import json
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from counterfactual_replay import MISSING_HOUR_ERRORS, iter_hour, mint_prefilter
from forward_gates import concentration_summary, payoff_summary, wilson_interval
from paper_bot.pool_health import ReserveState, sell_quote_sol

DEFAULT_RUN_GLOB = "output/paper/live_*"
DEFAULT_RULE = "scanner_pumpfun_amm_tp50_quote_guard"

OVERLAY_PER_SIDE = 0.0125  # deployed cost model, unchanged
PROBE_EARLY_MS = 2_000
PROBE_LATE_MS = 15_000
HORIZON_MS = 300_000
STALE_MS = 120_000  # a reserve snapshot older than this is not a quote
UNSELLABLE_RATIO = 0.01  # proceeds < 1 % of entry cost is dust
CATASTROPHIC_RETURN = -0.90
AGREEMENT_TOL = 0.05  # replay vs recorded +15 s quote, relative


@dataclass
class Swap:
    ts_ms: int
    token_reserve: float
    quote_reserve: float
    fee_rate: float


@dataclass
class MintPath:
    mint: str
    entry_ts_ms: int
    exit_ts_ms: int | None
    notional_sol: float
    tokens: float
    recorded_return: float
    recorded_first_probe: dict[str, Any] | None = None
    pool: str | None = None
    swaps: list[Swap] = field(default_factory=list)
    hours: list[str] = field(default_factory=list)
    # precomputed probe answers (used when the cohort comes from a saved run)
    early_proceeds: float | None = None
    late_proceeds: float | None = None

    @property
    def entry_cost(self) -> float:
        return self.notional_sol * (1.0 + OVERLAY_PER_SIDE)

    def state_at(self, probe_ms: int) -> ReserveState | None:
        """Reserves from the last swap at/before ``probe_ms`` (fresh only)."""
        last: Swap | None = None
        for swap in self.swaps:
            if swap.ts_ms <= probe_ms:
                last = swap
            else:
                break
        if last is None or probe_ms - last.ts_ms > STALE_MS:
            return None
        return ReserveState(
            mint=self.mint,
            timestamp_ms=last.ts_ms,
            pool=self.pool,
            reserve_model="constant_product",
            token_reserve=last.token_reserve,
            quote_reserve=last.quote_reserve,
            quote_price_sol=1.0,  # pump-amm quotes in SOL
            fee_rate=last.fee_rate,
            unsupported_reason=None,
        )

    def sell_at(self, probe_ms: int) -> float | None:
        if probe_ms == self.entry_ts_ms + PROBE_EARLY_MS and self.early_proceeds is not None:
            return self.early_proceeds
        if probe_ms == self.entry_ts_ms + PROBE_LATE_MS and self.late_proceeds is not None:
            return self.late_proceeds
        state = self.state_at(probe_ms)
        if state is None:
            return None
        return sell_quote_sol(state, self.tokens)


def _hour_of(ts_ms: float) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, UTC).strftime("%Y/%m/%d/%H")


def _hour_start_ms(hour: str) -> int:
    dt = datetime.strptime(hour, "%Y/%m/%d/%H").replace(tzinfo=UTC)
    return int(dt.timestamp() * 1000)


def _next_hour(hour: str) -> str:
    return _hour_of(_hour_start_ms(hour) + 3_600_000)


def _first_probe(row: dict[str, Any]) -> dict[str, Any] | None:
    evidence = row.get("quote_guard_evidence")
    if isinstance(evidence, str):
        try:
            evidence = json.loads(evidence)
        except json.JSONDecodeError:
            return None
    if not isinstance(evidence, list) or not evidence:
        return None
    first = evidence[0]
    return first if isinstance(first, dict) else None


def load_cohort(run_glob: str, rule: str) -> list[MintPath]:
    """One row per mint (earliest entry) for ``rule``, with the recorded probe."""
    best: dict[str, dict[str, Any]] = {}
    for run_dir in sorted(glob.glob(run_glob)):
        run_path = Path(run_dir)
        trades = run_path / "trades.jsonl"
        if not trades.exists():
            continue
        meta_rule = ""
        meta_path = run_path / "meta.json"
        if meta_path.exists():
            try:
                meta_rule = str(json.loads(meta_path.read_text(encoding="utf-8")).get("rule") or "")
            except json.JSONDecodeError:
                meta_rule = ""
        for line in trades.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if str(row.get("rule") or meta_rule) != rule:
                continue
            mint = str(row.get("mint") or "")
            entry = row.get("entry_ts_ms")
            ret = row.get("return_pct")
            if not mint or not isinstance(entry, (int, float)) or not isinstance(ret, (int, float)):
                continue
            prev = best.get(mint)
            if prev is None or entry < float(prev["entry_ts_ms"]):
                best[mint] = row

    cohort: list[MintPath] = []
    for mint in sorted(best):
        row = best[mint]
        notional = row.get("notional_sol")
        tokens = row.get("size")
        price = row.get("entry_price_sol")
        if not isinstance(notional, (int, float)) or notional <= 0:
            continue
        if not isinstance(tokens, (int, float)) or tokens <= 0:
            if isinstance(price, (int, float)) and price > 0:
                tokens = float(notional) / float(price)
            else:
                continue
        entry_ms = int(row["entry_ts_ms"])
        exit_ms = row.get("exit_ts_ms")
        cohort.append(
            MintPath(
                mint=mint,
                entry_ts_ms=entry_ms,
                exit_ts_ms=int(exit_ms) if isinstance(exit_ms, (int, float)) else None,
                notional_sol=float(notional),
                tokens=float(tokens),
                recorded_return=float(row["return_pct"]),
                recorded_first_probe=_first_probe(row),
            )
        )
    return cohort


def collect(
    cohort: list[MintPath],
    *,
    timeout: float = 120.0,
    progress: bool = False,
) -> dict[str, Any]:
    """Stream each needed hour once and fill every mint's swap list."""
    by_mint = {p.mint: p for p in cohort}
    by_hour: dict[str, set[str]] = defaultdict(set)
    for path in cohort:
        start = _hour_of(path.entry_ts_ms)
        end = _hour_of(path.entry_ts_ms + HORIZON_MS)
        path.hours = sorted({start, end})
        for hour in path.hours:
            by_hour[hour].add(path.mint)

    hours = sorted(by_hour)
    hour_stats: dict[str, Any] = {}
    for i, hour in enumerate(hours, 1):
        wanted = by_hour[hour]
        matched: Counter = Counter()

        def keep(obj: dict[str, Any]) -> bool:
            return obj.get("mint") in wanted

        status = "ok"
        try:
            for obj in iter_hour(
                hour,
                line_filter=keep,
                line_prefilter=mint_prefilter(wanted),
                timeout=timeout,
            ):
                mint = obj.get("mint")
                path = by_mint[mint]
                pool = obj.get("pool")
                if pool is not None and path.pool is None:
                    path.pool = str(pool)
                if pool != "pump-amm":
                    continue
                action = obj.get("action")
                tokens_in_pool = obj.get("tokensInPool")
                quote_in_pool = obj.get("quoteInPool")
                ts = obj.get("localTimestamp") or obj.get("timestamp")
                if not isinstance(tokens_in_pool, (int, float)) or not isinstance(quote_in_pool, (int, float)):
                    continue
                if not isinstance(ts, (int, float)):
                    continue
                rate = obj.get("poolFeeRate")
                if not isinstance(rate, (int, float)) or not (0.0 <= float(rate) < 1.0):
                    continue
                if action not in ("buy", "sell", "createPool"):
                    continue
                path.swaps.append(
                    Swap(
                        ts_ms=int(ts),
                        token_reserve=float(tokens_in_pool),
                        quote_reserve=float(quote_in_pool),
                        fee_rate=float(rate),
                    )
                )
                if action != "createPool":
                    matched["swaps"] += 1
        except MISSING_HOUR_ERRORS as exc:
            status = f"unavailable: {exc}"

        hour_stats[hour] = {"mints": len(wanted), "swaps": matched["swaps"], "status": status}
        if progress:
            print(
                f"[{i}/{len(hours)}] {hour} mints={len(wanted)} swaps={matched['swaps']} {status}",
                file=sys.stderr,
            )

    for path in cohort:
        path.swaps.sort(key=lambda s: s.ts_ms)
        path.early_proceeds = path.sell_at(path.entry_ts_ms + PROBE_EARLY_MS)
        path.late_proceeds = path.sell_at(path.entry_ts_ms + PROBE_LATE_MS)
    return hour_stats


def _arm_return(proceeds: float | None, entry_cost: float, recorded_return: float) -> float:
    """The probe acts only on a *dust* quote; a missing quote is not evidence.

    A missing replay quote means no pump-amm swap was streamed at or before the
    probe time. That is a coverage gap, not proof the pool was empty — several
    such mints went on to return +20 % to +35 %. Treating it as "exit at zero"
    would invent losses, so the recorded outcome is kept and the row is marked
    not measurable.
    """
    if proceeds is None:
        return recorded_return
    if proceeds < UNSELLABLE_RATIO * entry_cost:
        return proceeds * (1.0 - OVERLAY_PER_SIDE) / entry_cost - 1.0
    return recorded_return


def _rate_block(
    early_rows: list[dict[str, Any]],
    late_rows: list[dict[str, Any]],
    paired_rows: list[dict[str, Any]],
    *,
    key: str,
) -> dict[str, Any]:
    early_bad = sum(1 for r in early_rows if r[key + "_early"])
    late_bad = sum(1 for r in late_rows if r[key + "_late"])
    both = sum(1 for r in paired_rows if r[key + "_early"] and r[key + "_late"])
    early_only = sum(1 for r in paired_rows if r[key + "_early"] and not r[key + "_late"])
    late_only = sum(1 for r in paired_rows if r[key + "_late"] and not r[key + "_early"])
    discordant = early_only + late_only
    return {
        "early_n": len(early_rows),
        "late_n": len(late_rows),
        "early_unsellable": early_bad,
        "late_unsellable": late_bad,
        "early_unsellable_rate": early_bad / len(early_rows) if early_rows else None,
        "late_unsellable_rate": late_bad / len(late_rows) if late_rows else None,
        "delta_pp": (
            100.0 * (early_bad / len(early_rows) - late_bad / len(late_rows))
            if early_rows and late_rows
            else None
        ),
        "early_wilson": wilson_interval(early_bad, len(early_rows)),
        "late_wilson": wilson_interval(late_bad, len(late_rows)),
        "paired": {
            "both_unsellable": both,
            "early_only": early_only,
            "late_only": late_only,
            "discordant": discordant,
            "mcnemar_exact_p": _binom_two_sided(early_only, discordant) if discordant else None,
        },
    }


def evaluate(cohort: list[MintPath], hour_stats: dict[str, Any]) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for path in cohort:
        early = path.sell_at(path.entry_ts_ms + PROBE_EARLY_MS)
        late = path.sell_at(path.entry_ts_ms + PROBE_LATE_MS)
        cost = path.entry_cost
        early_dust = early is not None and early < UNSELLABLE_RATIO * cost
        late_dust = late is not None and late < UNSELLABLE_RATIO * cost
        # a probe only exists while the position is still open
        early_ok = path.exit_ts_ms is None or path.exit_ts_ms > path.entry_ts_ms + PROBE_EARLY_MS
        late_ok = path.exit_ts_ms is None or path.exit_ts_ms > path.entry_ts_ms + PROBE_LATE_MS

        recorded_quote_sol = None
        probe = path.recorded_first_probe or {}
        out_amount = probe.get("out_amount")
        if isinstance(out_amount, (int, float)) and out_amount > 0:
            recorded_quote_sol = float(out_amount) / 1e9

        rows.append(
            {
                "mint": path.mint,
                "day": _hour_of(path.entry_ts_ms)[:10].replace("/", "-"),
                "entry_ts_ms": path.entry_ts_ms,
                "exit_ts_ms": path.exit_ts_ms,
                "entry_cost": cost,
                "tokens": path.tokens,
                "swaps": len(path.swaps),
                "early_proceeds": early,
                "late_proceeds": late,
                "early_applicable": early_ok,
                "late_applicable": late_ok,
                # "dust": a real quote came back worth ~nothing
                "dust_early": early_dust and early_ok,
                "dust_late": late_dust and late_ok,
                # "strict": a missing quote is also counted (the literal reading)
                "strict_early": (early is None or early_dust) and early_ok,
                "strict_late": (late is None or late_dust) and late_ok,
                "recorded_quote_sol": recorded_quote_sol,
                "recorded_return": path.recorded_return,
                "early_return": _arm_return(early, cost, path.recorded_return) if early_ok else path.recorded_return,
                "late_return": _arm_return(late, cost, path.recorded_return) if late_ok else path.recorded_return,
            }
        )

    n = len(rows)
    early_rows = [r for r in rows if r["early_applicable"]]
    late_rows = [r for r in rows if r["late_applicable"]]
    paired_rows = [r for r in rows if r["early_applicable"] and r["late_applicable"]]

    primary = {
        "measured": _rate_block(early_rows, late_rows, paired_rows, key="dust"),
        "strict": _rate_block(early_rows, late_rows, paired_rows, key="strict"),
        "definitions": {
            "measured": "unsellable = a real full-position sell quote worth < 1 % of entry cost",
            "strict": "unsellable = the above OR no replay quote at the probe (literal 'no_route')",
            "why_both": (
                "A missing replay quote is a coverage gap, not an empty pool: 5 of the 7 "
                "mints with no quote at +2 s went on to return +5 % to +35 %. Both readings "
                "are reported so the verdict does not rest on which one flatters the lane."
            ),
        },
    }

    paired = [r for r in rows if r["late_proceeds"] and r["recorded_quote_sol"]]
    deviations = [
        (r["late_proceeds"] - r["recorded_quote_sol"]) / r["recorded_quote_sol"]
        for r in paired
    ]
    agreement = {
        "n": len(deviations),
        "median_rel_dev": _median(deviations),
        "share_within_5pct": (
            sum(1 for d in deviations if abs(d) <= AGREEMENT_TOL) / len(deviations)
            if deviations
            else None
        ),
        "note": (
            "Replay-reconstructed +15 s full-size sell vs the Jupiter quote the lane "
            "recorded at its first probe. Agreement here is what licenses the +2 s arm."
        ),
    }

    by_day: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_day[row["day"]].append(row)

    day_split = {}
    for day in sorted(by_day):
        day_rows = by_day[day]
        day_early = [r for r in day_rows if r["early_applicable"]]
        day_late = [r for r in day_rows if r["late_applicable"]]
        day_split[day] = {
            "n": len(day_rows),
            "early_unsellable_measured": sum(1 for r in day_early if r["dust_early"]),
            "early_unsellable_strict": sum(1 for r in day_early if r["strict_early"]),
            "early_n": len(day_early),
            "late_unsellable_measured": sum(1 for r in day_late if r["dust_late"]),
            "late_unsellable_strict": sum(1 for r in day_late if r["strict_late"]),
            "late_n": len(day_late),
            "mean_early_return": _mean([r["early_return"] for r in day_rows]),
            "mean_late_return": _mean([r["late_return"] for r in day_rows]),
        }

    early_returns = [r["early_return"] for r in rows]
    late_returns = [r["late_return"] for r in rows]
    early_cat = sum(1 for v in early_returns if v <= CATASTROPHIC_RETURN)
    late_cat = sum(1 for v in late_returns if v <= CATASTROPHIC_RETURN)

    # concentration on the *change* the probe makes
    deltas = [
        {
            "mint": r["mint"],
            "pnl_sol": (r["early_return"] - r["late_return"]) * r["entry_cost"],
            "exit_ts_ms": r["exit_ts_ms"] or r["entry_ts_ms"],
        }
        for r in rows
    ]

    return {
        "n": n,
        "primary": primary,
        "secondary": {
            "mean_early_return": _mean(early_returns),
            "mean_late_return": _mean(late_returns),
            "mean_recorded_return": _mean([r["recorded_return"] for r in rows]),
            "early_catastrophic_rate": early_cat / n if n else None,
            "late_catastrophic_rate": late_cat / n if n else None,
            "recorded_catastrophic_rate": sum(
                1 for r in rows if r["recorded_return"] <= CATASTROPHIC_RETURN
            )
            / n
            if n
            else None,
            "payoff_early": payoff_summary(
                [r["early_return"] * r["entry_cost"] for r in rows], early_returns
            ),
            "payoff_late": payoff_summary(
                [r["late_return"] * r["entry_cost"] for r in rows], late_returns
            ),
            "concentration_of_delta": concentration_summary(deltas),
        },
        "validation": agreement,
        "day_split": day_split,
        "coverage": {
            "mints": n,
            "mints_with_swaps": sum(1 for r in rows if r["swaps"]),
            "mints_with_early_quote": sum(1 for r in rows if r["early_proceeds"] is not None),
            "mints_with_late_quote": sum(1 for r in rows if r["late_proceeds"] is not None),
            "hours": len(hour_stats),
            "hours_unavailable": sum(1 for h in hour_stats.values() if h.get("status") != "ok"),
        },
        "cost_model": {
            "overlay_per_side": OVERLAY_PER_SIDE,
            "note": "deployed model, unchanged; recoverable ATA rent is not an expense",
        },
        "note": (
            "Replay counterfactual of the frozen L1 lane. No lane, gate, threshold or "
            "cost changed. Candidate only if the acceptance block in docs/ENTRY2S_LANE.md "
            "is met; nothing is shipped by this run."
        ),
    }


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2


def _binom_two_sided(successes: int, trials: int) -> float:
    """Exact two-sided binomial p-value at p=0.5 (McNemar exact test)."""
    if trials <= 0:
        return 1.0
    from math import comb

    k = min(successes, trials - successes)
    tail = sum(comb(trials, i) for i in range(k + 1)) / (2**trials)
    return min(1.0, 2.0 * tail)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-glob", default=DEFAULT_RUN_GLOB)
    parser.add_argument("--rule", default=DEFAULT_RULE)
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--artifact", default="")
    parser.add_argument("--rows", action="store_true", help="include per-mint rows")
    parser.add_argument("--progress", action="store_true")
    args = parser.parse_args(argv)

    cohort = load_cohort(args.run_glob, args.rule)
    if not cohort:
        print(f"no cohort rows for {args.rule!r} under {args.run_glob!r}", file=sys.stderr)
        return 2

    hour_stats = collect(cohort, timeout=args.timeout, progress=args.progress)
    report = evaluate(cohort, hour_stats)
    report["rule"] = args.rule
    if args.rows:
        report["rows"] = [
            {
                "mint": p.mint,
                "entry_ts_ms": p.entry_ts_ms,
                "swaps": len(p.swaps),
                "early_proceeds": p.sell_at(p.entry_ts_ms + PROBE_EARLY_MS),
                "late_proceeds": p.sell_at(p.entry_ts_ms + PROBE_LATE_MS),
                "recorded_return": p.recorded_return,
            }
            for p in cohort
        ]

    text = json.dumps(report, indent=2, sort_keys=True, default=str)
    if args.artifact:
        Path(args.artifact).parent.mkdir(parents=True, exist_ok=True)
        Path(args.artifact).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
