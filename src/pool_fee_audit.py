#!/usr/bin/env python3
"""Measure the pool fee actually charged on the lane's own pools, from replay.

Why this exists
---------------
``docs/EXECUTION_FEE_AUDIT.md`` left one number unmeasured: the real all-in
cost of a fill. A funded round trip would measure it directly, but this project
is read-only research, so that leg cannot be run here. What *can* be measured
without spending anything is the dominant component of the cost: the pump-amm
**pool fee** the lane's own pools charge, read straight off the replay stream's
reserve deltas. That is a measurement of what the quote already embedded, not
an assumption.

This is **read-only measurement**. It changes no lane, gate, threshold, cost
model, or frozen verdict. It computes **no PnL**.

How the fee is measured (no reliance on the ``poolFeeRate`` label)
------------------------------------------------------------------
Each replay swap carries the pool reserves *after* the trade
(``tokensInPool`` / ``quoteInPool``) plus the trade's own amounts. Keeping the
previous event's reserves for the same pool gives the exact reserve delta, and
a constant-product pool fixes the fee:

* **buy**  (quote in ``Q``, tokens out ``T``):
  ``T0 = t * Q / (q + Q)``, ``fee = 1 - T / T0``
* **sell** (tokens in ``T``, quote out ``Q``):
  ``Q0 = q * T / (t + T)``, ``fee = 1 - Q / Q0``

A trade whose reserve delta does not match its own amount is a multi-pool
route or an aggregate and is skipped (counted, not guessed). The measured fee
is then compared with the event's ``poolFeeRate`` label; agreement validates
both. Both are reported.

Run
---
    env PYTHONPATH=src .venv/bin/python src/pool_fee_audit.py --json
    env PYTHONPATH=src .venv/bin/python src/pool_fee_audit.py \
        --rule scanner_pumpfun_amm_tp50_quote_guard --json --artifact out.json

Streaming rules from ``docs/ENTRY2S_LANE.md`` are inherited from
``counterfactual_replay.iter_hour``: one hour at a time, streamed, nothing
persisted.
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

DEFAULT_RUN_GLOB = "output/paper/live_*"
DEFAULT_RULE = "scanner_pumpfun_amm_tp50_quote_guard"
# Reserve-delta tolerance: replay amounts are floats with ~6-9 significant
# digits, so allow a relative error well above float noise but far below a
# real fee (0.3 % = 3e-3).
REL_TOL = 2e-4


@dataclass
class MintSample:
    mint: str
    entry_ts_ms: int
    exit_ts_ms: int | None
    pool: str | None = None
    pool_id: str | None = None
    label_rates: Counter = field(default_factory=Counter)
    fees: list[float] = field(default_factory=list)
    events: int = 0
    swaps: int = 0
    skipped_aggregate: int = 0
    first_event_ms: int | None = None
    last_event_ms: int | None = None
    priority_fees: list[float] = field(default_factory=list)

    @property
    def label_rate(self) -> float | None:
        if not self.label_rates:
            return None
        return self.label_rates.most_common(1)[0][0]

    @property
    def median_fee(self) -> float | None:
        return _median(self.fees)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mint": self.mint,
            "pool": self.pool,
            "label_rate": self.label_rate,
            "median_fee": self.median_fee,
            "fees": self.fees,
            "events": self.events,
            "swaps": self.swaps,
            "skipped_aggregate": self.skipped_aggregate,
            "first_event_ms": self.first_event_ms,
            "last_event_ms": self.last_event_ms,
            "entry_ts_ms": self.entry_ts_ms,
            "exit_ts_ms": self.exit_ts_ms,
        }


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2


def _quantile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))
    return ordered[idx]


def load_lane_trades(run_glob: str, rule: str) -> list[dict[str, Any]]:
    """One row per mint (earliest entry) for ``rule``, with entry/exit ms."""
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
            row_rule = str(row.get("rule") or meta_rule)
            if row_rule != rule:
                continue
            mint = str(row.get("mint") or "")
            entry = row.get("entry_ts_ms")
            if not mint or not isinstance(entry, (int, float)):
                continue
            entry = int(entry)
            prev = best.get(mint)
            if prev is None or entry < int(prev["entry_ts_ms"]):
                best[mint] = {
                    "mint": mint,
                    "entry_ts_ms": entry,
                    "exit_ts_ms": row.get("exit_ts_ms"),
                    "return_pct": row.get("return_pct"),
                }
    return [best[m] for m in sorted(best)]


def _hour_of(ts_ms: float) -> str:
    dt = datetime.fromtimestamp(ts_ms / 1000, UTC)
    return dt.strftime("%Y/%m/%d/%H")


def measure_fee(prev_q: float, prev_t: float, obj: dict[str, Any]) -> float | None:
    """Constant-product fee implied by one swap's reserve delta, or ``None``."""
    action = obj.get("action")
    post_q = obj.get("quoteInPool")
    post_t = obj.get("tokensInPool")
    amount = obj.get("quoteAmount")
    tokens = obj.get("tokenAmount")
    if not all(isinstance(x, (int, float)) for x in (post_q, post_t, amount, tokens)):
        return None
    if prev_q <= 0 or prev_t <= 0 or amount <= 0 or tokens <= 0:
        return None

    if action == "buy":
        dq = post_q - prev_q
        if abs(dq - amount) > REL_TOL * amount:
            return None  # aggregate / routed: reserve delta != this leg
        t0 = prev_t * amount / (prev_q + amount)
        if t0 <= 0:
            return None
        fee = 1.0 - tokens / t0
    elif action == "sell":
        dq = prev_q - post_q
        if abs(dq - amount) > REL_TOL * amount:
            return None
        q0 = prev_q * tokens / (prev_t + tokens)
        if q0 <= 0:
            return None
        fee = 1.0 - amount / q0
    else:
        return None

    # A real pump-amm fee lives in (0, 10 %]; anything else is a bad leg.
    if not (0.0 < fee <= 0.10):
        return None
    return fee


def collect(
    trades: list[dict[str, Any]],
    *,
    timeout: float = 120.0,
    max_hours: int | None = None,
    progress: bool = False,
) -> tuple[dict[str, MintSample], dict[str, Any]]:
    samples: dict[str, MintSample] = {
        t["mint"]: MintSample(
            mint=t["mint"],
            entry_ts_ms=int(t["entry_ts_ms"]),
            exit_ts_ms=int(t["exit_ts_ms"]) if isinstance(t.get("exit_ts_ms"), (int, float)) else None,
        )
        for t in trades
    }

    by_hour: dict[str, set[str]] = defaultdict(set)
    for mint, sample in samples.items():
        by_hour[_hour_of(sample.entry_ts_ms)].add(mint)

    hours = sorted(by_hour)
    if max_hours is not None:
        hours = hours[:max_hours]

    hour_stats: dict[str, Any] = {}
    for i, hour in enumerate(hours, 1):
        wanted = by_hour[hour]
        # previous reserves per pool, within this hour
        prev: dict[str, tuple[float, float]] = {}
        counts: Counter = Counter()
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
                counts["events"] += 1
                sample = samples[mint]
                sample.events += 1
                ts = obj.get("localTimestamp") or obj.get("timestamp")
                if isinstance(ts, (int, float)):
                    if sample.first_event_ms is None or ts < sample.first_event_ms:
                        sample.first_event_ms = int(ts)
                    if sample.last_event_ms is None or ts > sample.last_event_ms:
                        sample.last_event_ms = int(ts)
                pool = obj.get("pool")
                if pool is not None and sample.pool is None:
                    sample.pool = str(pool)
                pool_id = str(obj.get("poolId") or "")
                if pool_id and sample.pool_id is None:
                    sample.pool_id = pool_id
                rate = obj.get("poolFeeRate")
                if isinstance(rate, (int, float)):
                    sample.label_rates[round(float(rate), 6)] += 1
                pfe = obj.get("priorityFee")
                if isinstance(pfe, (int, float)):
                    sample.priority_fees.append(float(pfe))

                if pool != "pump-amm":
                    continue
                action = obj.get("action")
                if action not in ("buy", "sell"):
                    if action == "createPool":
                        post_q, post_t = obj.get("quoteInPool"), obj.get("tokensInPool")
                        if isinstance(post_q, (int, float)) and isinstance(post_t, (int, float)):
                            prev[pool_id] = (float(post_q), float(post_t))
                    continue
                sample.swaps += 1
                matched["swaps"] += 1
                key = pool_id or str(obj.get("mint"))
                pq, pt = prev.get(key, (0.0, 0.0))
                fee = measure_fee(pq, pt, obj) if pq and pt else None
                if fee is None:
                    sample.skipped_aggregate += 1
                    matched["skipped"] += 1
                else:
                    sample.fees.append(fee)
                    matched["measured"] += 1
                post_q, post_t = obj.get("quoteInPool"), obj.get("tokensInPool")
                if isinstance(post_q, (int, float)) and isinstance(post_t, (int, float)):
                    prev[key] = (float(post_q), float(post_t))
        except MISSING_HOUR_ERRORS as exc:
            status = f"unavailable: {exc}"

        hour_stats[hour] = {"mints": len(wanted), "status": status, **dict(counts), **dict(matched)}
        if progress:
            print(
                f"[{i}/{len(hours)}] {hour} mints={len(wanted)} "
                f"events={counts['events']} swaps={matched['swaps']} "
                f"measured={matched['measured']}",
                file=sys.stderr,
            )
    return samples, hour_stats


def summarise(samples: dict[str, MintSample], hour_stats: dict[str, Any]) -> dict[str, Any]:
    measured_mints = [s for s in samples.values() if s.fees]
    labelled_mints = [s for s in samples.values() if s.label_rate is not None]

    per_mint_medians = [s.median_fee for s in measured_mints if s.median_fee is not None]
    all_fees = [f for s in samples.values() for f in s.fees]

    label_counts = Counter(round(s.label_rate, 6) for s in labelled_mints if s.label_rate is not None)

    # Agreement between the measured median and the label, on mints that have both.
    agree = 0
    compared = 0
    for s in measured_mints:
        if s.label_rate is None or s.median_fee is None:
            continue
        compared += 1
        if abs(s.median_fee - s.label_rate) <= 1e-3:
            agree += 1

    coverage = {
        "mints": len(samples),
        "mints_with_events": sum(1 for s in samples.values() if s.events),
        "mints_with_pump_amm_swaps": sum(1 for s in samples.values() if s.swaps),
        "mints_with_measured_fee": len(measured_mints),
        "mints_with_label_rate": len(labelled_mints),
        "hours": len(hour_stats),
        "hours_unavailable": sum(1 for h in hour_stats.values() if h.get("status") != "ok"),
    }

    pool_types = Counter(s.pool for s in samples.values() if s.pool)

    return {
        "coverage": coverage,
        "pool_types": dict(pool_types),
        "label_rate_distribution": {
            f"{rate * 100:.2f}%": n for rate, n in sorted(label_counts.items())
        },
        "measured_fee_pooled": {
            "n": len(all_fees),
            "p05": _quantile(all_fees, 0.05),
            "p25": _quantile(all_fees, 0.25),
            "median": _median(all_fees),
            "p75": _quantile(all_fees, 0.75),
            "p95": _quantile(all_fees, 0.95),
            "mean": (sum(all_fees) / len(all_fees)) if all_fees else None,
        },
        "measured_fee_per_mint": {
            "n": len(per_mint_medians),
            "p05": _quantile(per_mint_medians, 0.05),
            "p25": _quantile(per_mint_medians, 0.25),
            "median": _median(per_mint_medians),
            "p75": _quantile(per_mint_medians, 0.75),
            "p95": _quantile(per_mint_medians, 0.95),
            "mean": (sum(per_mint_medians) / len(per_mint_medians)) if per_mint_medians else None,
        },
        "label_vs_measured": {
            "compared": compared,
            "agree_within_0.1pp": agree,
            "agreement_rate": (agree / compared) if compared else None,
        },
        "priority_fee_sol": {
            "n": sum(len(s.priority_fees) for s in samples.values()),
            "median": _median([f for s in samples.values() for f in s.priority_fees]),
            "p95": _quantile([f for s in samples.values() for f in s.priority_fees], 0.95),
            "max": max((f for s in samples.values() for f in s.priority_fees), default=None),
        },
        "hours": hour_stats,
        "note": (
            "Measured pool fee is already inside the quote's outAmount; it is not "
            "an extra cost on top. No PnL computed. Nothing retuned."
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-glob", default=DEFAULT_RUN_GLOB)
    parser.add_argument("--rule", default=DEFAULT_RULE)
    parser.add_argument("--max-hours", type=int, default=None)
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--artifact", default="", help="write the JSON report here")
    parser.add_argument("--per-mint", action="store_true", help="include per-mint rows")
    parser.add_argument("--progress", action="store_true")
    args = parser.parse_args(argv)

    trades = load_lane_trades(args.run_glob, args.rule)
    if not trades:
        print(f"no trades for rule {args.rule!r} under {args.run_glob!r}", file=sys.stderr)
        return 2

    samples, hour_stats = collect(
        trades, timeout=args.timeout, max_hours=args.max_hours, progress=args.progress
    )
    report = summarise(samples, hour_stats)
    report["rule"] = args.rule
    report["trades"] = len(trades)
    if args.per_mint:
        report["mints"] = [s.to_dict() for s in samples.values()]

    text = json.dumps(report, indent=2, sort_keys=True, default=str)
    if args.artifact:
        Path(args.artifact).parent.mkdir(parents=True, exist_ok=True)
        Path(args.artifact).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
