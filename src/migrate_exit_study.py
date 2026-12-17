#!/usr/bin/env python3
"""Exit-tail study for the 60 s pump.fun migrate lane.

Entry is the frozen lane: a WSOL-quoted ``migrate`` at
``quoteInPool >= 30 SOL``, then the first ``buy`` print within 5 s whose
canonical notional is at least 0.01 SOL. The baseline exit is the last print at
or before ``entry + 60 s``. Each stop variant exits at the first print after
entry at or below ``entry * (1 - stop)``, and falls back to the baseline mark
when the stop never fires.

Everything is point-in-time: a stop only sees prints after the entry print and
at or before the 60 s deadline. No look-ahead, no backdating, no forced close
beyond the frozen horizon. Costs are 1.25 % per side and the return is capped at
+999 %, the same conventions as the lane and the exit study.

This is report-only research. It does not touch the lane, the frozen samples or
any live path.

Usage::

    env PYTHONPATH=src .venv/bin/python src/migrate_exit_study.py \
        --days 2026-11-21 --limit-files 1 --stops 10 20 30

    env PYTHONPATH=src .venv/bin/python src/migrate_exit_study.py \
        --days 2026-11-18 2026-11-19 2026-11-20 2026-11-21 2026-11-22
"""

from __future__ import annotations

import argparse
import io
import json
import re
import statistics
import sys
from pathlib import Path
from typing import Any, Iterable

import zstandard

REPLAY_ROOT = Path("/mnt/HDD/PumpAPI_Replay_Zst")
WSOL_MINT = "So11111111111111111111111111111111111111112"
POOLS = frozenset({"meteora-damm-v2", "pump-amm"})
DEFAULT_DAYS = (
    "2026-11-18",
    "2026-11-19",
    "2026-11-20",
    "2026-11-21",
    "2026-11-22",
)
DEFAULT_STOPS = (10.0, 15.0, 20.0, 25.0, 30.0, 40.0, 50.0)

MINT_RE = re.compile(rb'"mint":"([^"]{20,64})"')
ACTION_RE = re.compile(rb'"action":"([a-z]+)"')
TIMESTAMP_RE = re.compile(rb'"timestamp":(\d{10,16})')
PRICE_RE = re.compile(rb'"priceSol":([0-9eE.+-]+)')
# The August/October archives predate ``priceSol`` and carry the same
# SOL-per-token value under ``price`` (verified equal on a day that has both).
PRICE_ALT_RE = re.compile(rb'"price":([0-9eE.+-]+)')
QUOTE_RE = re.compile(rb'"quoteAmount":([0-9eE.+-]+)')
QUOTE_MINT_RE = re.compile(rb'"quoteMint":"([^"]+)"')
QUOTE_PRICE_RE = re.compile(rb'"quotePriceSol":([0-9eE.+-]+)')
TOKEN_RE = re.compile(rb'"tokenAmount":([0-9eE.+-]+)')
QUOTE_IN_POOL_RE = re.compile(rb'"quoteInPool":([0-9eE.+-]+)')
POOL_RE = re.compile(rb'"pool":"([^"]+)"')
POOL_ID_RE = re.compile(rb'"poolId":"([^"]+)"')
MCAP_RE = re.compile(rb'"marketCapSol":([0-9eE.+-]+)')
INITIAL_BUY_RE = re.compile(rb'"initialBuy":([0-9eE.+-]+)')
TOKEN_PROGRAM_RE = re.compile(rb'"tokenProgram":"([^"]+)"')


def _float(pattern: re.Pattern[bytes], line: bytes) -> float | None:
    match = pattern.search(line)
    if match is None:
        return None
    try:
        value = float(match.group(1))
    except ValueError:
        return None
    return value if value == value else None


def _price(line: bytes) -> float | None:
    """SOL per token, from ``priceSol`` or the older ``price`` field."""
    value = _float(PRICE_RE, line)
    if value is not None:
        return value
    return _float(PRICE_ALT_RE, line)


def _notional(line: bytes) -> float | None:
    quote_amount = _float(QUOTE_RE, line)
    quote_mint_match = QUOTE_MINT_RE.search(line)
    quote_mint = quote_mint_match.group(1).decode() if quote_mint_match else None
    quote_price = _float(QUOTE_PRICE_RE, line)
    if quote_amount is not None and quote_amount > 0:
        if quote_mint == WSOL_MINT:
            return quote_amount
        if quote_price is not None and quote_price > 0:
            return quote_amount * quote_price
    token_amount = _float(TOKEN_RE, line)
    price = _price(line)
    if token_amount and price:
        return token_amount * price
    return None


def iter_lines(path: Path) -> Iterable[bytes]:
    with path.open("rb") as handle:
        reader = zstandard.ZstdDecompressor().stream_reader(handle)
        buffered = io.BufferedReader(reader, buffer_size=1 << 20)
        yield from buffered


def _finalize(
    candidate: dict[str, Any],
    all_prints: list[tuple[int, float, int]],
    entry_prints: list[tuple[int, float, float]],
    *,
    entry_window_ms: int,
    horizon_ms: int,
    stops: tuple[float, ...],
    horizons_s: tuple[float, ...] = (),
    entry_rule: str = "qualifying",
    keep_prints: bool = False,
) -> dict[str, Any] | None:
    """Price one candidate with the frozen entry and every exit variant."""
    trigger_ts = candidate["trigger_ts"]
    entry: tuple[int, float, float] | None = None
    if entry_rule == "first":
        first_buy = candidate.get("first_buy")
        if first_buy is not None:
            ts, px, notional = first_buy
            if trigger_ts <= ts <= trigger_ts + entry_window_ms:
                entry = (ts, px, notional if notional is not None else 0.0)
    else:
        for ts, px, notional in entry_prints:
            if trigger_ts <= ts <= trigger_ts + entry_window_ms:
                entry = (ts, px, notional)
                break
    if entry is None:
        return None
    entry_ts, entry_px, entry_notional = entry
    deadline = entry_ts + horizon_ms
    window = [
        (ts, px, side)
        for ts, px, side in all_prints
        if entry_ts <= ts <= deadline
    ]
    if not window:
        return None
    baseline_px = window[-1][1]
    horizon_px: dict[str, float] = {}
    horizon_ts: dict[str, int] = {}
    for horizon in horizons_s:
        target = entry_ts + int(horizon * 1000)
        seen = [item for item in window if item[0] <= target]
        if seen:
            horizon_px[f"{horizon:g}"] = seen[-1][1]
            horizon_ts[f"{horizon:g}"] = seen[-1][0]
    stop_px: dict[str, float] = {}
    stop_ts: dict[str, int] = {}
    stop_hit: dict[str, bool] = {}
    for stop in stops:
        level = entry_px * (1.0 - stop / 100.0)
        hit = next(
            ((ts, px) for ts, px, _side in window if ts > entry_ts and px <= level),
            None,
        )
        if hit is None:
            stop_px[f"{stop:g}"] = baseline_px
            stop_ts[f"{stop:g}"] = window[-1][0]
            stop_hit[f"{stop:g}"] = False
        else:
            stop_px[f"{stop:g}"] = hit[1]
            stop_ts[f"{stop:g}"] = hit[0]
            stop_hit[f"{stop:g}"] = True
    record = {
        "mint": candidate["mint"],
        "pool": candidate["pool"],
        "pool_id": candidate.get("pool_id"),
        "liquidity_sol": candidate["liquidity_sol"],
        "mcap_sol": candidate.get("mcap_sol"),
        "initial_buy": candidate.get("initial_buy"),
        "token_program": candidate.get("token_program"),
        "trigger_ts": trigger_ts,
        "trigger_px": candidate.get("trigger_px"),
        "first_print": candidate.get("first_print"),
        "first_buy": candidate.get("first_buy"),
        "entry_ts": entry_ts,
        "entry_px": entry_px,
        "entry_notional": entry_notional,
        "deadline_ts": deadline,
        "baseline_px": baseline_px,
        "horizon_px": horizon_px,
        "horizon_ts": horizon_ts,
        "stop_px": stop_px,
        "stop_ts": stop_ts,
        "stop_hit": stop_hit,
        "prints": len(window),
    }
    if keep_prints:
        record["series"] = window
    return record


def scan_day(
    day: str,
    *,
    min_liquidity_sol: float,
    entry_window_ms: int,
    horizon_ms: int,
    min_notional_sol: float,
    stops: tuple[float, ...],
    horizons_s: tuple[float, ...] = (),
    entry_rule: str = "qualifying",
    limit_files: int = 0,
    keep_prints: bool = False,
    replay_root: Path = REPLAY_ROOT,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    day_dir = replay_root / day
    files = sorted(day_dir.glob("*.jsonl.zst"))
    if limit_files:
        files = files[:limit_files]
    pending: dict[str, dict[str, Any]] = {}
    all_prints: dict[str, list[tuple[int, float, int]]] = {}
    entry_prints: dict[str, list[tuple[int, float, float]]] = {}
    records: list[dict[str, Any]] = []
    raw_migrations = 0
    qualified = 0
    rejects = {
        "non_wsol": 0,
        "other_pool": 0,
        "low_liquidity": 0,
        "bad_line": 0,
        "no_entry": 0,
        "missing_pool_id": 0,
        "foreign_pool_print": 0,
        "unknown_pool_print": 0,
    }
    last_ts = 0

    def flush(cutoff: int) -> None:
        for mint in list(pending):
            candidate = pending[mint]
            if candidate["trigger_ts"] + horizon_ms + entry_window_ms >= cutoff:
                continue
            record = _finalize(
                candidate,
                all_prints.get(mint, []),
                entry_prints.get(mint, []),
                entry_window_ms=entry_window_ms,
                horizon_ms=horizon_ms,
                stops=stops,
                horizons_s=horizons_s,
                entry_rule=entry_rule,
                keep_prints=keep_prints,
            )
            if record is None:
                rejects["no_entry"] += 1
            del pending[mint]
            all_prints.pop(mint, None)
            entry_prints.pop(mint, None)
            if record is not None:
                records.append(record)

    for path in files:
        for line in iter_lines(path):
            action_match = ACTION_RE.search(line)
            if action_match is None:
                continue
            action = action_match.group(1)
            if action not in (b"migrate", b"buy", b"sell"):
                continue
            mint_match = MINT_RE.search(line)
            if mint_match is None:
                continue
            mint = mint_match.group(1).decode()
            ts = _float(TIMESTAMP_RE, line)
            if ts is None:
                continue
            ts = int(ts)

            if action == b"migrate":
                raw_migrations += 1
                if mint in pending:
                    continue
                quote_match = QUOTE_MINT_RE.search(line)
                pool_match = POOL_RE.search(line)
                liquidity = _float(QUOTE_IN_POOL_RE, line)
                if quote_match is None or pool_match is None or liquidity is None:
                    rejects["bad_line"] += 1
                    continue
                if quote_match.group(1).decode() != WSOL_MINT:
                    rejects["non_wsol"] += 1
                    continue
                if pool_match.group(1).decode() not in POOLS:
                    rejects["other_pool"] += 1
                    continue
                if liquidity < min_liquidity_sol:
                    rejects["low_liquidity"] += 1
                    continue
                pool_id_match = POOL_ID_RE.search(line)
                if pool_id_match is None:
                    rejects["missing_pool_id"] += 1
                    continue
                qualified += 1
                token_program_match = TOKEN_PROGRAM_RE.search(line)
                pending[mint] = {
                    "mint": mint,
                    "trigger_ts": ts,
                    "pool": pool_match.group(1).decode(),
                    "pool_id": pool_id_match.group(1).decode(),
                    "liquidity_sol": liquidity,
                    "trigger_px": _price(line),
                    "first_print": None,
                    "first_buy": None,
                    "mcap_sol": _float(MCAP_RE, line),
                    "initial_buy": _float(INITIAL_BUY_RE, line),
                    "token_program": (
                        token_program_match.group(1).decode()
                        if token_program_match
                        else None
                    ),
                }
                all_prints[mint] = []
                entry_prints[mint] = []
                last_ts = max(last_ts, ts)
                continue

            if mint not in pending:
                continue
            last_ts = max(last_ts, ts)
            event_pool_match = POOL_ID_RE.search(line)
            if event_pool_match is None:
                rejects["unknown_pool_print"] += 1
                continue
            if event_pool_match.group(1).decode() != pending[mint]["pool_id"]:
                rejects["foreign_pool_print"] += 1
                continue
            px = _price(line)
            if px is None or px <= 0:
                continue
            trigger_ts = pending[mint]["trigger_ts"]
            if ts < trigger_ts:
                continue
            # Every print in the watch window from the selected pool marks the
            # position. Foreign-pool and unknown-pool prints were rejected above.
            if ts <= trigger_ts + horizon_ms + entry_window_ms:
                all_prints[mint].append((ts, px, 1 if action == b"buy" else 0))
                if ts <= trigger_ts + entry_window_ms:
                    if pending[mint]["first_print"] is None:
                        pending[mint]["first_print"] = (ts, px)
                    if action == b"buy" and pending[mint]["first_buy"] is None:
                        pending[mint]["first_buy"] = (ts, px, _notional(line))
            if action == b"buy":
                notional = _notional(line)
                if notional is not None and notional >= min_notional_sol:
                    if ts <= trigger_ts + entry_window_ms:
                        entry_prints[mint].append((ts, px, notional))
        flush(last_ts)

    # Anything still open at the last timestamp is truncated at the day edge.
    dropped = len(pending)
    pending.clear()
    all_prints.clear()
    entry_prints.clear()
    return records, {
        "day": day,
        "files": len(files),
        "raw_migrations": raw_migrations,
        "qualified_migrations": qualified,
        "trades": len(records),
        "dropped_truncated": dropped,
        "rejects": rejects,
        "last_ts": last_ts,
    }


def _policy_stats(
    records: list[dict[str, Any]],
    *,
    fee: float,
    notional_sol: float,
    key: str,
) -> dict[str, Any]:
    returns: list[float] = []
    pnls: list[float] = []
    for record in records:
        entry = record["entry_px"]
        if key == "baseline":
            exit_px = record["baseline_px"]
        elif key.startswith("h"):
            exit_px = record["horizon_px"][key[1:]]
        else:
            exit_px = record["stop_px"][key]
        raw = min(exit_px / entry - 1.0, 9.99)
        net = (1.0 + raw) * (1.0 - fee) / (1.0 + fee) - 1.0
        returns.append(raw)
        pnls.append(notional_sol * net)
    wins = sum(1 for value in pnls if value > 0)
    gains = sum(value for value in pnls if value > 0)
    losses = -sum(value for value in pnls if value < 0)
    ordered = sorted(returns)
    return {
        "n": len(records),
        "win_rate": wins / len(records) if records else None,
        "mean_return": statistics.mean(returns) if returns else None,
        "median_return": statistics.median(returns) if returns else None,
        "p10_return": ordered[int(0.10 * len(ordered))] if ordered else None,
        "p90_return": ordered[int(0.90 * len(ordered))] if ordered else None,
        "profit_factor": gains / losses if losses else None,
        "catastrophic": (
            sum(1 for value in returns if value <= -0.99) / len(returns)
            if returns
            else None
        ),
        "tail_40": (
            sum(1 for value in returns if value <= -0.40) / len(returns)
            if returns
            else None
        ),
        "pnl_sol": sum(pnls) if pnls else 0.0,
    }


def run(args: argparse.Namespace) -> dict[str, Any]:
    stops = tuple(sorted(args.stops))
    horizons = tuple(sorted(args.horizons))
    days: list[dict[str, Any]] = []
    all_records: list[dict[str, Any]] = []
    for day in args.days:
        records, meta = scan_day(
            day,
            min_liquidity_sol=args.min_liquidity_sol,
            entry_window_ms=args.entry_window_ms,
            horizon_ms=args.horizon_ms,
            min_notional_sol=args.min_notional_sol,
            stops=stops,
            horizons_s=horizons,
            entry_rule=args.entry_rule,
            limit_files=args.limit_files,
            keep_prints=args.keep_prints,
            replay_root=args.replay_root,
        )
        policies = {
            "baseline": _policy_stats(
                records, fee=args.fee, notional_sol=args.notional_sol, key="baseline"
            )
        }
        for stop in stops:
            policies[f"stop{stop:g}"] = _policy_stats(
                records, fee=args.fee, notional_sol=args.notional_sol, key=f"{stop:g}"
            )
        for horizon in horizons:
            policies[f"h{horizon:g}"] = _policy_stats(
                records, fee=args.fee, notional_sol=args.notional_sol, key=f"h{horizon:g}"
            )
        days.append({"meta": meta, "policies": policies})
        all_records.extend(records)
        print(
            f"{day}: {meta['trades']} trades (qual {meta['qualified_migrations']}, "
            f"raw {meta['raw_migrations']}), baseline "
            f"{policies['baseline']['pnl_sol']:+.4f} SOL",
            flush=True,
        )
    combined = {
        "baseline": _policy_stats(
            all_records, fee=args.fee, notional_sol=args.notional_sol, key="baseline"
        )
    }
    for stop in stops:
        combined[f"stop{stop:g}"] = _policy_stats(
            all_records, fee=args.fee, notional_sol=args.notional_sol, key=f"{stop:g}"
        )
    for horizon in horizons:
        combined[f"h{horizon:g}"] = _policy_stats(
            all_records, fee=args.fee, notional_sol=args.notional_sol, key=f"h{horizon:g}"
        )
    return {
        "config": {
            "days": list(args.days),
            "replay_root": str(args.replay_root),
            "min_liquidity_sol": args.min_liquidity_sol,
            "entry_window_ms": args.entry_window_ms,
            "horizon_ms": args.horizon_ms,
            "min_notional_sol": args.min_notional_sol,
            "fee": args.fee,
            "notional_sol": args.notional_sol,
            "stops_pct": list(stops),
            "horizons_s": list(horizons),
            "entry_rule": args.entry_rule,
        },
        "days": days,
        "combined": combined,
        "records": all_records,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", nargs="+", default=list(DEFAULT_DAYS))
    parser.add_argument(
        "--replay-root",
        type=Path,
        default=REPLAY_ROOT,
        help="directory holding <YYYY-MM-DD>/*.jsonl.zst (default: %(default)s)",
    )
    parser.add_argument("--min-liquidity-sol", type=float, default=30.0)
    parser.add_argument("--entry-window-ms", type=int, default=5_000)
    parser.add_argument("--horizon-ms", type=int, default=60_000)
    parser.add_argument("--min-notional-sol", type=float, default=0.01)
    parser.add_argument("--fee", type=float, default=0.0125)
    parser.add_argument("--notional-sol", type=float, default=0.1)
    parser.add_argument(
        "--stops",
        nargs="+",
        type=float,
        default=list(DEFAULT_STOPS),
        help="absolute drawdown stops in percent",
    )
    parser.add_argument(
        "--limit-files",
        type=int,
        default=0,
        help="smoke test: read only the first N hourly files of each day",
    )
    parser.add_argument(
        "--entry-rule",
        choices=("qualifying", "first"),
        default="qualifying",
        help="entry at the first notional-qualifying buy (lane) or the first buy print (study)",
    )
    parser.add_argument(
        "--horizons",
        nargs="+",
        type=float,
        default=[],
        help="extra exit horizons in seconds (baseline stays --horizon-ms)",
    )
    parser.add_argument(
        "--keep-prints",
        action="store_true",
        help="store the 60 s print series per trade in the artifact (diagnostics)",
    )
    parser.add_argument(
        "--artifact",
        type=Path,
        default=Path("output/backtest/migrate_exit_study/artifact.json"),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.days:
        raise SystemExit("--days must not be empty")
    if any(stop <= 0 or stop >= 100 for stop in args.stops):
        raise SystemExit("--stops must be in (0, 100)")
    payload = run(args)
    args.artifact.parent.mkdir(parents=True, exist_ok=True)
    args.artifact.write_text(json.dumps(payload, separators=(",", ":")))
    print(f"wrote {args.artifact}", file=sys.stderr)
    print(json.dumps(payload["combined"], indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
