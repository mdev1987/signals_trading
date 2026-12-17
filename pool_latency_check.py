#!/usr/bin/env python3
"""Pool-locked replay sensitivity for the v8-nocap entry rule.

This is a **replay sensitivity study, not a live-executable PnL result**.
It does not include Jupiter routing, quote availability, failed transactions,
priority fees or fill-vs-quote slippage. The primary output uses feed prints;
the optional ``--reserve-sim`` block prices the 0.2 SOL round trip against the
selected pool's latest constant-product reserve snapshot and is still not an
instruction-level simulator.

Fixes against the first draft
-----------------------------
  * fails closed when a migration has no usable ``poolId`` (locked mode);
  * counts unknown-pool prints separately instead of matching ``None`` to
    ``None``;
  * enforces ``0 <= event_ts - migration_ts <= window``;
  * sorts each mint's events and counts out-of-order input lines;
  * selects the first qualifying BUY from the sorted stream;
  * treats a missing exit price as censored and reports skips explicitly;
  * uses the lane's canonical SOL-notional rule;
  * optionally runs the project's direct constant-product reserve quote
    (pool fee and price impact embedded) at the same latency points.

Usage
-----
    python pool_latency_check.py HOUR.jsonl.zst [HOUR.jsonl.zst ...]
    python pool_latency_check.py --reserve-sim HOUR.jsonl.zst ...
"""

from __future__ import annotations

import argparse
import bisect
import io
import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

WSOL = "So11111111111111111111111111111111111111112"
LATENCIES_MS = (0, 500, 1000, 2000)
COSTS = (0.0125, 0.0155)  # pool overlay / + platform/impact sensitivity
HOLD_MS = 30_000
STAKE_SOL = 0.2
WINDOW_MS = 45_000
ENTRY_DEADLINE_MS = 150
MIN_NOTIONAL_SOL = 0.01
FIRST_PRINT_FLOOR_SOL = 0.5


def _float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return out if math.isfinite(out) else None


def canonical_notional_sol(event: dict[str, Any]) -> float | None:
    """Mirror ``stream_migrate_lane.canonical_notional_sol`` verbatim."""
    quote_amount = _float(event.get("quoteAmount"))
    quote_mint = event.get("quoteMint")
    quote_price = _float(event.get("quotePriceSol"))
    if quote_amount is not None and quote_amount > 0:
        if quote_mint == WSOL:
            return quote_amount
        if quote_price is not None and quote_price > 0:
            return quote_amount * quote_price
    token_amount = _float(event.get("tokenAmount"))
    price_sol = _float(event.get("priceSol"))
    if token_amount and price_sol:
        return token_amount * price_sol
    return None


def read_lines(path: str) -> Iterable[str]:
    if path.endswith(".zst") or path.endswith(".zstd"):
        import zstandard

        with open(path, "rb") as fh:
            reader = zstandard.ZstdDecompressor().stream_reader(fh)
            yield from io.TextIOWrapper(reader, encoding="utf-8")
    else:
        with open(path, encoding="utf-8") as fh:
            yield from fh


def load_reserve_helpers() -> tuple[Any, Any, Any] | None:
    """Import the project's reserve snapshot/quote helpers when available."""
    src = Path(__file__).resolve().parent / "src"
    if src.is_dir() and str(src) not in sys.path:
        sys.path.insert(0, str(src))
    try:
        from execution_simulator import (  # type: ignore[import-not-found]
            direct_buy_quote,
            direct_sell_quote,
            snapshot_from_event,
        )
    except Exception:
        return None
    return snapshot_from_event, direct_buy_quote, direct_sell_quote


def collect(
    paths: list[str],
    *,
    window_ms: int,
    entry_deadline_ms: int,
    min_notional_sol: float,
    keep_snapshots: bool,
) -> tuple[dict[str, dict[str, Any]], int, Counter[str]]:
    helpers = load_reserve_helpers() if keep_snapshots else None
    snapshot_from_event = helpers[0] if helpers else None

    tracks: dict[str, dict[str, Any]] = {}
    counts: Counter[str] = Counter()
    last_ts = 0
    previous_ts: int | None = None
    sequence = 0

    for path in paths:
        for line in read_lines(path):
            try:
                event = json.loads(line)
            except (ValueError, TypeError):
                continue
            if not isinstance(event, dict):
                continue
            action = event.get("action")
            mint = event.get("mint")
            ts = event.get("timestamp")
            if action not in ("migrate", "buy", "sell") or not mint:
                continue
            if not isinstance(ts, int):
                continue
            if previous_ts is not None and ts < previous_ts:
                counts["out_of_order_lines"] += 1
            previous_ts = ts
            last_ts = max(last_ts, ts)
            sequence += 1

            if action == "migrate":
                if mint in tracks:
                    continue
                if event.get("quoteMint") != WSOL or event.get("pool") != "pump-amm":
                    continue
                if (_float(event.get("quoteInPool")) or 0) < 30:
                    continue
                raw_pool_id = str(event.get("poolId") or "").strip()
                if not raw_pool_id:
                    counts["missing_migration_pool_id"] += 1
                track: dict[str, Any] = {
                    "ts": ts,
                    "pool_id": raw_pool_id,
                    "events": [],
                    "snapshots": [],
                    "snapshot_ts": [],
                }
                if (
                    keep_snapshots
                    and snapshot_from_event is not None
                    and raw_pool_id
                ):
                    snap = snapshot_from_event(event)
                    if (
                        snap is not None
                        and snap.unsupported_reason is None
                        and snap.pool_id == raw_pool_id
                        and snap.quote_mint == WSOL
                    ):
                        track["snapshots"].append(snap)
                        track["snapshot_ts"].append(ts)
                tracks[mint] = track
                continue

            track = tracks.get(mint)
            if track is None:
                continue
            age = ts - track["ts"]
            if age < 0:
                counts["negative_event_age"] += 1
                continue
            if age > window_ms:
                continue
            px = _float(event.get("priceSol"))
            if px is None or px <= 0:
                continue
            event_pool = str(event.get("poolId") or "").strip() or None
            track["events"].append(
                (
                    ts,
                    px,
                    action,
                    canonical_notional_sol(event),
                    event_pool,
                    sequence,
                )
            )
            if (
                keep_snapshots
                and snapshot_from_event is not None
                and track["pool_id"]
                and event_pool == track["pool_id"]
            ):
                snap = snapshot_from_event(event)
                if (
                    snap is not None
                    and snap.unsupported_reason is None
                    and snap.pool_id == track["pool_id"]
                    and snap.quote_mint == WSOL
                ):
                    track["snapshots"].append(snap)
                    track["snapshot_ts"].append(ts)

    for track in tracks.values():
        track["events"].sort(key=lambda ev: (ev[0], ev[5]))
        if track["snapshots"]:
            pairs = sorted(
                zip(track["snapshot_ts"], track["snapshots"]),
                key=lambda item: item[0],
            )
            track["snapshot_ts"] = [item[0] for item in pairs]
            track["snapshots"] = [item[1] for item in pairs]
    return tracks, last_ts, counts


def price_at(events: list[tuple[Any, ...]], ts: int) -> float | None:
    best: float | None = None
    for event in events:
        if event[0] > ts:
            break
        best = event[1]
    return best


def snapshot_at(track: dict[str, Any], ts: int) -> Any | None:
    timestamps = track["snapshot_ts"]
    if not timestamps:
        return None
    index = bisect.bisect_right(timestamps, ts)
    if index <= 0:
        return None
    return track["snapshots"][index - 1]


def _pnl(entry: float, leave: float, cost: float, stake_sol: float) -> float:
    ret = min(leave / entry - 1.0, 9.99)
    return stake_sol * ((1.0 + ret) * (1.0 - cost) / (1.0 + cost) - 1.0)


def _pf(pnls: list[float]) -> float:
    gains = sum(x for x in pnls if x > 0)
    losses = -sum(x for x in pnls if x < 0)
    return gains / losses if losses else float("inf")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+")
    parser.add_argument("--hold-ms", type=int, default=HOLD_MS)
    parser.add_argument("--stake-sol", type=float, default=STAKE_SOL)
    parser.add_argument("--window-ms", type=int, default=WINDOW_MS)
    parser.add_argument("--entry-deadline-ms", type=int, default=ENTRY_DEADLINE_MS)
    parser.add_argument("--min-notional-sol", type=float, default=MIN_NOTIONAL_SOL)
    parser.add_argument(
        "--first-print-floor-sol",
        type=float,
        default=FIRST_PRINT_FLOOR_SOL,
    )
    parser.add_argument(
        "--reserve-sim",
        action="store_true",
        help="also price the 0.2 SOL round trip from selected-pool reserves",
    )
    args = parser.parse_args(argv)

    hold_ms = args.hold_ms

    tracks, last_ts, counts = collect(
        args.paths,
        window_ms=args.window_ms,
        entry_deadline_ms=args.entry_deadline_ms,
        min_notional_sol=args.min_notional_sol,
        keep_snapshots=args.reserve_sim,
    )
    if not tracks:
        print("no qualifying migrations found", file=sys.stderr)
        return 1

    foreign = 0
    unknown = 0
    for track in tracks.values():
        for event in track["events"]:
            if event[4] is None:
                unknown += 1
            elif track["pool_id"] and event[4] != track["pool_id"]:
                foreign += 1
    print(
        f"migrations {len(tracks)} "
        f"(missing poolId: {counts['missing_migration_pool_id']}) | "
        f"foreign prints: {foreign} | unknown-pool prints: {unknown} | "
        f"out-of-order lines: {counts['out_of_order_lines']} | "
        f"negative-age events: {counts['negative_event_age']}"
    )

    reserve_helpers = load_reserve_helpers() if args.reserve_sim else None
    direct_buy_quote = reserve_helpers[1] if reserve_helpers else None
    direct_sell_quote = reserve_helpers[2] if reserve_helpers else None

    for locked in (False, True):
        for latency in LATENCIES_MS:
            rows: dict[tuple[float, str], list[float]] = defaultdict(list)
            reserve_rows: dict[tuple[float, str], list[float]] = defaultdict(list)
            reserve_skips: Counter[str] = Counter()
            no_first = 0
            below_floor = 0
            censored = 0
            for track in tracks.values():
                if locked and not track["pool_id"]:
                    no_first += 1
                    continue
                events = [
                    event
                    for event in track["events"]
                    if not locked or event[4] == track["pool_id"]
                ]
                first = next(
                    (
                        event
                        for event in events
                        if event[2] == "buy"
                        and event[3] is not None
                        and event[3] >= args.min_notional_sol
                        and 0
                        <= event[0] - track["ts"]
                        <= args.entry_deadline_ms
                    ),
                    None,
                )
                if first is None:
                    no_first += 1
                    continue
                if first[3] < args.first_print_floor_sol:
                    below_floor += 1
                    continue
                t0 = first[0]
                exit_target = t0 + hold_ms + 2 * latency
                if exit_target > last_ts:
                    censored += 1
                    continue
                entry_ts = t0 + latency
                entry = price_at(events, entry_ts) if latency else first[1]
                leave = price_at(events, exit_target)
                if entry is None or leave is None:
                    censored += 1
                    continue
                group = "<10" if first[3] < 10 else ">=10"

                for cost in COSTS:
                    pnl = _pnl(entry, leave, cost, args.stake_sol)
                    rows[cost, "all"].append(pnl)
                    rows[cost, group].append(pnl)

                if (
                    locked
                    and args.reserve_sim
                    and direct_buy_quote is not None
                    and direct_sell_quote is not None
                ):
                    entry_snap = snapshot_at(track, entry_ts)
                    exit_snap = snapshot_at(track, exit_target)
                    if entry_snap is None or exit_snap is None:
                        reserve_skips["no_reserve_snapshot"] += 1
                        continue
                    try:
                        buy = direct_buy_quote(
                            entry_snap.token_reserve,
                            entry_snap.quote_reserve,
                            entry_snap.fee_rate,
                            args.stake_sol,
                            entry_snap.quote_price_sol or 1.0,
                        )
                        sell = direct_sell_quote(
                            exit_snap.token_reserve,
                            exit_snap.quote_reserve,
                            exit_snap.fee_rate,
                            buy["token_out"],
                            exit_snap.quote_price_sol or 1.0,
                        )
                    except (TypeError, ValueError, ZeroDivisionError):
                        reserve_skips["reserve_quote_invalid"] += 1
                        continue
                    pnl = sell["quote_net_sol"] - args.stake_sol
                    reserve_rows[latency, "all"].append(pnl)
                    reserve_rows[latency, group].append(pnl)

            for (cost, group), pnls in sorted(rows.items()):
                print(
                    f"{'locked ' if locked else 'anypool'} "
                    f"lat={latency:>4}ms cost={cost:.2%} first={group:<4} "
                    f"n={len(pnls):>4} pnl={sum(pnls):+.4f} PF={_pf(pnls):.2f}"
                )
            if no_first or below_floor or censored:
                print(
                    f"  skipped: no_first={no_first} "
                    f"below_floor={below_floor} censored={censored}"
                )
            if locked and args.reserve_sim:
                for (lat, group), pnls in sorted(reserve_rows.items()):
                    if lat != latency:
                        continue
                    print(
                        f"reserve lat={latency:>4}ms first={group:<4} "
                        f"n={len(pnls):>4} pnl={sum(pnls):+.4f} PF={_pf(pnls):.2f}"
                    )
                if reserve_skips:
                    print(
                        "  reserve skipped: "
                        + " ".join(
                            f"{key}={value}"
                            for key, value in sorted(reserve_skips.items())
                        )
                    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
