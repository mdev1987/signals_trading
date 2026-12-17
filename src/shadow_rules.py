#!/usr/bin/env python3
"""Counterfactual shadow-rule ledger on the same parent stream.

A shadow rule is never a new independent sample. It re-prices the *same*
closed parent trades under one deterministic alternative exit rule, so its
rows are dependent on the parent rows and cannot be promoted from an in-sample
shadow profit factor. Every row and summary carries explicit provenance flags
(``same_parent_stream``, ``independent_sample: false``,
``promotion_eligible: false``).

Two rules are provided, matching the pre-registered screen questions:

* ``hard_stop`` — stop at ``-stop_pct`` of the entry print;
* ``ratchet`` — after reaching ``activation_ret``, exit on a ``giveback``
  fraction from the peak mark.

The lane's ``marks.jsonl`` records only the min/max mark range. A hard stop can
be bounded from ``min_px`` / ``min_ret`` (recorded with an explicit
``threshold_bound`` source). A ratchet needs the order of marks and is marked
unavailable unless ordered mark points are supplied. Nothing here writes into a
run directory unless the caller explicitly asks for an output path.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Iterable, Sequence

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from stream_migrate_lane import trade_return  # noqa: E402

DEFAULT_FEE = 0.0125
DEFAULT_NOTIONAL_SOL = 0.2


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


def _float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return out if math.isfinite(out) else None


def _int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _key(row: dict[str, Any]) -> tuple[str, int] | None:
    mint = str(row.get("mint") or "")
    entry_ts = _int(row.get("entry_ts"))
    if not mint or entry_ts is None:
        return None
    return mint, entry_ts


def _mark_index(marks: Iterable[dict[str, Any]]) -> dict[tuple[str, int], dict[str, Any]]:
    index: dict[tuple[str, int], dict[str, Any]] = {}
    for row in marks:
        key = _key(row)
        if key is not None:
            index[key] = row
    return index


def _ordered_points(mark: dict[str, Any]) -> list[tuple[int, float]] | None:
    for key in ("marks", "points", "path"):
        raw = mark.get(key)
        if not isinstance(raw, list):
            continue
        points: list[tuple[int, float]] = []
        for item in raw:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                ts = _int(item[0])
                px = _float(item[1])
            elif isinstance(item, dict):
                ts = _int(item.get("ts", item.get("timestamp")))
                px = _float(item.get("px", item.get("price_sol")))
            else:
                continue
            if ts is not None and px is not None and px > 0:
                points.append((ts, px))
        if points:
            points.sort(key=lambda point: point[0])
            return points
    return None


def _shadow_row(
    trade: dict[str, Any],
    *,
    parent_stream_id: str,
    rule: str,
    parameter: dict[str, Any],
    pnl_sol: float | None,
    exit_reason: str,
    exit_px: float | None,
    status: str,
    detail: dict[str, Any] | None = None,
) -> dict[str, Any]:
    key = _key(trade)
    parent_pnl = _float(trade.get("pnl_sol"))
    row: dict[str, Any] = {
        "record_kind": "counterfactual_shadow_row",
        "parent_stream_id": parent_stream_id,
        "parent_trade_key": (
            f"{key[0]}|{key[1]}" if key is not None else None
        ),
        "rule": rule,
        "parameter": parameter,
        "same_parent_stream": True,
        "independent_sample": False,
        "dependent_on_parent_row": True,
        "in_sample_shadow": True,
        "promotion_eligible": False,
        "status": status,
        "parent_pnl_sol": parent_pnl,
        "shadow_pnl_sol": pnl_sol,
        "delta_vs_parent_sol": (
            pnl_sol - parent_pnl
            if pnl_sol is not None and parent_pnl is not None
            else None
        ),
        "exit_reason": exit_reason,
        "exit_px": exit_px,
    }
    if detail:
        row["detail"] = detail
    return row


def record_shadows(
    trades: Sequence[dict[str, Any]],
    marks: Sequence[dict[str, Any]],
    *,
    parent_stream_id: str,
    stops: Sequence[float] = (0.15, 0.25, 0.35),
    ratchets: Sequence[tuple[float, float]] = ((0.25, 0.20),),
    fee: float = DEFAULT_FEE,
    notional_sol: float = DEFAULT_NOTIONAL_SOL,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    mark_index = _mark_index(marks)
    rows: list[dict[str, Any]] = []

    # Baseline: parent itself, explicitly not a new sample.
    for trade in trades:
        parent_pnl = _float(trade.get("pnl_sol"))
        rows.append(
            _shadow_row(
                trade,
                parent_stream_id=parent_stream_id,
                rule="horizon_parent_baseline",
                parameter={},
                pnl_sol=parent_pnl,
                exit_reason=str(trade.get("exit_reason") or "horizon"),
                exit_px=_float(trade.get("exit_px")),
                status="evaluated_copy_of_parent",
                detail={"copy_of_parent": True},
            )
        )

    for stop_pct in stops:
        parameter = {"stop_pct": float(stop_pct)}
        for trade in trades:
            key = _key(trade)
            mark = mark_index.get(key) if key is not None else None
            entry_px = _float(trade.get("entry_px")) or 0.0
            if mark is None or entry_px <= 0:
                rows.append(
                    _shadow_row(
                        trade,
                        parent_stream_id=parent_stream_id,
                        rule="hard_stop",
                        parameter=parameter,
                        pnl_sol=None,
                        exit_reason="unavailable",
                        exit_px=None,
                        status="unavailable_missing_mark",
                    )
                )
                continue
            entry_ts = _int(trade.get("entry_ts"))
            exit_ts = _int(trade.get("exit_ts"))
            points = _ordered_points(mark)
            stopped_px: float | None = None
            exit_reason = "parent_exit"
            source = "parent_exit"
            if points and entry_ts is not None:
                for ts, px in points:
                    if ts < entry_ts:
                        continue
                    if exit_ts is not None and ts > exit_ts:
                        break
                    if px / entry_px - 1.0 <= -stop_pct:
                        stopped_px = px
                        exit_reason = "stop"
                        source = "ordered_mark_first_cross"
                        break
            else:
                min_px = _float(mark.get("min_px"))
                min_ret = _float(mark.get("min_ret"))
                touched = (
                    (min_ret is not None and min_ret <= -stop_pct)
                    or (
                        min_px is not None
                        and min_px / entry_px - 1.0 <= -stop_pct
                    )
                )
                if touched:
                    stopped_px = entry_px * (1.0 - stop_pct)
                    exit_reason = "stop"
                    source = "threshold_bound_from_min_ret"
            if stopped_px is not None:
                ret, pnl = trade_return(
                    entry_px, stopped_px, fee=fee, notional_sol=notional_sol
                )
                rows.append(
                    _shadow_row(
                        trade,
                        parent_stream_id=parent_stream_id,
                        rule="hard_stop",
                        parameter=parameter,
                        pnl_sol=pnl,
                        exit_reason=exit_reason,
                        exit_px=stopped_px,
                        status="evaluated",
                        detail={
                            "exit_price_source": source,
                            "return_pct": ret,
                            "approximation": (
                                source != "ordered_mark_first_cross"
                            ),
                        },
                    )
                )
            else:
                exit_px = _float(trade.get("exit_px"))
                ret, pnl = trade_return(
                    entry_px, exit_px, fee=fee, notional_sol=notional_sol
                )
                rows.append(
                    _shadow_row(
                        trade,
                        parent_stream_id=parent_stream_id,
                        rule="hard_stop",
                        parameter=parameter,
                        pnl_sol=pnl,
                        exit_reason=str(trade.get("exit_reason") or "horizon"),
                        exit_px=exit_px,
                        status="evaluated",
                        detail={
                            "exit_price_source": "parent_exit_not_stopped",
                            "return_pct": ret,
                        },
                    )
                )

    for activation_ret, giveback in ratchets:
        parameter = {
            "activation_ret": float(activation_ret),
            "giveback_fraction": float(giveback),
        }
        for trade in trades:
            key = _key(trade)
            mark = mark_index.get(key) if key is not None else None
            entry_px = _float(trade.get("entry_px")) or 0.0
            points = _ordered_points(mark) if mark is not None else None
            if mark is None or entry_px <= 0 or not points:
                rows.append(
                    _shadow_row(
                        trade,
                        parent_stream_id=parent_stream_id,
                        rule="ratchet",
                        parameter=parameter,
                        pnl_sol=None,
                        exit_reason="unavailable",
                        exit_px=None,
                        status="unavailable_needs_ordered_mark_path",
                    )
                )
                continue
            entry_ts = _int(trade.get("entry_ts"))
            exit_ts = _int(trade.get("exit_ts"))
            peak_px = entry_px
            activated = False
            exit_px = _float(trade.get("exit_px"))
            exit_reason = str(trade.get("exit_reason") or "horizon")
            source = "parent_exit_not_triggered"
            for ts, px in points:
                if entry_ts is not None and ts < entry_ts:
                    continue
                if exit_ts is not None and ts > exit_ts:
                    break
                if px > peak_px:
                    peak_px = px
                if peak_px / entry_px - 1.0 >= activation_ret:
                    activated = True
                if activated and px <= peak_px * (1.0 - giveback):
                    exit_px = px
                    exit_reason = "ratchet"
                    source = "ordered_mark_first_ratchet"
                    break
            ret, pnl = trade_return(
                entry_px, exit_px, fee=fee, notional_sol=notional_sol
            )
            rows.append(
                _shadow_row(
                    trade,
                    parent_stream_id=parent_stream_id,
                    rule="ratchet",
                    parameter=parameter,
                    pnl_sol=pnl,
                    exit_reason=exit_reason,
                    exit_px=exit_px,
                    status="evaluated",
                    detail={
                        "exit_price_source": source,
                        "activated": activated,
                        "return_pct": ret,
                    },
                )
            )

    summary = summarize_shadows(rows, parent_stream_id=parent_stream_id)
    return rows, summary


def _pf(pnls: list[float]) -> float | None:
    gains = sum(x for x in pnls if x > 0)
    losses = -sum(x for x in pnls if x < 0)
    return (gains / losses) if losses > 0 else None


def summarize_shadows(
    rows: Sequence[dict[str, Any]], *, parent_stream_id: str
) -> dict[str, Any]:
    by_rule: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        label = str(row.get("rule"))
        parameter = row.get("parameter") or {}
        if parameter:
            label += ":" + ",".join(
                f"{k}={v}" for k, v in sorted(parameter.items())
            )
        by_rule.setdefault(label, []).append(row)
    rules: dict[str, Any] = {}
    for label, group in sorted(by_rule.items()):
        statuses = Counter(str(r.get("status")) for r in group)
        evaluated = [
            r
            for r in group
            if str(r.get("status") or "").startswith("evaluated")
            and r.get("shadow_pnl_sol") is not None
        ]
        pnls = [float(r["shadow_pnl_sol"]) for r in evaluated]
        parent = [
            float(r["parent_pnl_sol"])
            for r in evaluated
            if r.get("parent_pnl_sol") is not None
        ]
        rules[label] = {
            "n_rows": len(group),
            "n_evaluated": len(evaluated),
            "status_counts": dict(sorted(statuses.items())),
            "shadow_pnl_sol": sum(pnls) if pnls else 0.0,
            "shadow_profit_factor": _pf(pnls),
            "parent_pnl_sol_same_rows": sum(parent) if parent else 0.0,
            "delta_vs_parent_sol": (
                sum(pnls) - sum(parent)
                if pnls and len(parent) == len(pnls)
                else None
            ),
        }
    return {
        "record_kind": "counterfactual_shadow_summary",
        "parent_stream_id": parent_stream_id,
        "same_parent_stream": True,
        "independent_sample": False,
        "dependent_samples": True,
        "in_sample_shadow": True,
        "promotion_eligible": False,
        "warning": (
            "shadow rules are recorded on the same parent stream, not an "
            "independent sample; never promote from a high in-sample shadow PF"
        ),
        "rules": rules,
    }


def _parse_ratchets(values: Sequence[str]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for value in values:
        if ":" not in value:
            raise ValueError(f"ratchet must be activation:giveback, got {value}")
        a, b = value.split(":", 1)
        out.append((float(a), float(b)))
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path)
    parser.add_argument("--trades", type=Path)
    parser.add_argument("--marks", type=Path)
    parser.add_argument("--parent-stream-id", default=None)
    parser.add_argument("--stops", default="0.15,0.25,0.35")
    parser.add_argument(
        "--ratchets",
        nargs="*",
        default=["0.25:0.20"],
        help="activation_ret:giveback fraction pairs",
    )
    parser.add_argument("--fee", type=float, default=DEFAULT_FEE)
    parser.add_argument("--notional-sol", type=float, default=DEFAULT_NOTIONAL_SOL)
    parser.add_argument("--out", type=Path, help="write shadow JSONL rows here")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    trades_path = args.trades
    marks_path = args.marks
    if args.run_dir is not None:
        trades_path = trades_path or args.run_dir / "trades.jsonl"
        marks_path = marks_path or args.run_dir / "marks.jsonl"
    if trades_path is None:
        parser.error("--run-dir or --trades is required")
    trades = read_jsonl(trades_path)
    marks = read_jsonl(marks_path) if marks_path is not None else []
    parent_id = args.parent_stream_id
    if parent_id is None:
        digest = hashlib.sha256(
            trades_path.read_bytes()
        ).hexdigest()[:12]
        parent_id = f"{trades_path.name}:{digest}"
    stops = [float(x) for x in args.stops.split(",") if x.strip()]
    ratchets = _parse_ratchets(args.ratchets)
    rows, summary = record_shadows(
        trades,
        marks,
        parent_stream_id=parent_id,
        stops=stops,
        ratchets=ratchets,
        fee=args.fee,
        notional_sol=args.notional_sol,
    )
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("w", encoding="utf-8") as handle:
            for row in rows:
                handle.write(json.dumps(row, separators=(",", ":")) + "\n")
    if args.json:
        print(json.dumps(summary, indent=2, sort_keys=True))
    else:
        print(f"parent stream {parent_id} trades={len(trades)} marks={len(marks)}")
        print("same_parent_stream=true independent_sample=false promotion_eligible=false")
        for label, block in summary["rules"].items():
            print(
                f"{label:48s} eval={block['n_evaluated']}/{block['n_rows']} "
                f"shadow_pnl={block['shadow_pnl_sol']:+.4f} "
                f"PF={block['shadow_profit_factor']} "
                f"delta={block['delta_vs_parent_sol']}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
