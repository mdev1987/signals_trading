#!/usr/bin/env python3
"""Replay the v8 entry rule with a one-parameter stop and measure the trade.

This is a **research harness**, not the lane. It reads raw PumpAPI archives
(``*.jsonl.zst``), applies the frozen v8 entry contract signal-only (migration
gate, 0.5 SOL first print, 150 ms deadline, 30 s horizon), and then asks what a
hard stop at ``-X %`` of the entry print would have done.

Why it exists: the v8 paper sample cannot answer that question. ``trades.jsonl``
stores only entry and exit, so a stop can be upper-bounded but not measured, and
the frozen lane must not be edited mid-sample. This script replays the same
signal on archive days with the full mark path, and sweeps the stop level. The
result is **in-sample** by construction: every archive day was already used to
develop the gate. It sizes the effect and chooses a parameter to pre-register;
it is not evidence of edge. The forward v9 run is the test.

Fidelity notes, all deliberate:

* No Jupiter quotes exist in the archive. Fills are the feed print, optionally
  marked with ``--entry-slippage-bps`` / ``--exit-slippage-bps``. Live v8 also
  quotes the entry, so the archive read is optimistic; run the 50 bps variant.
* The stop is evaluated on the same 250 ms cadence as the lane, using the first
  print at or after each boundary.
* A position without a print inside ``freshness_ms`` of its deadline is a
  write-off at -100 %, exactly like the lane.
* Entries still open when the source ends are censored, not marked.
* ``max_open`` is enforced, but at ~3 trades/h and a 30 s hold it does not bind.

Examples::

    python src/v9_stop_study.py \\
        --sources /mnt/HDD/PumpAPI_Replay_Zst/2026-11-21 \\
        --stops 0,0.15,0.25,0.35,0.40,0.50 \\
        --entry-slippage-bps 50 --exit-slippage-bps 50 \\
        --shadow-fee 0.01985 \\
        --out output/studies/v9_stop_2026-11-21
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

try:  # optional, same policy as the lane
    import orjson

    def _loads(raw: bytes | str) -> Any:
        return orjson.loads(raw)

except ImportError:  # pragma: no cover - exercised only without orjson
    def _loads(raw: bytes | str) -> Any:
        return json.loads(raw)


SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from stream_migrate_lane import (  # noqa: E402
    DEFAULT_POOLS,
    WSOL_MINT,
    canonical_notional_sol,
    is_liquidity_candidate,
    pick_exit_price,
    to_float,
    trade_return,
)


@dataclass(slots=True)
class Pending:
    mint: str
    trigger_ts: int
    expires_ts: int
    liquidity_sol: float
    pool: str
    mcap_sol: float | None
    quote_mint: str
    pool_id: str = ""


@dataclass(slots=True)
class Open:
    mint: str
    trigger_ts: int
    entry_ts: int
    entry_px: float
    liquidity_sol: float
    pool: str
    mcap_sol: float | None
    delay_ms: int
    first_print_sol: float
    marks: list[tuple[int, float]] = field(default_factory=list)
    pool_id: str = ""
    foreign_prints: int = 0
    unknown_pool_prints: int = 0

    @property
    def deadline_ts(self) -> int:
        return self.entry_ts + self.horizon_ms

    horizon_ms: int = 30_000
    # Wallet that signed the first qualifying BUY print. PIT: the archive
    # carries ``txSigner`` on every event, so this is the buyer of the entry
    # print and can be labelled against CabalSpy without any look-ahead.
    first_print_signer: str | None = None


@dataclass(frozen=True, slots=True)
class StudyConfig:
    min_liquidity_sol: float = 30.0
    allowed_pools: frozenset[str] = DEFAULT_POOLS
    entry_deadline_ms: int = 150
    entry_window_ms: int = 5_000
    min_notional_sol: float = 0.01
    min_first_print_sol: float = 0.5
    horizon_ms: int = 30_000
    tick_ms: int = 250
    freshness_ms: int = 60_000
    max_open: int = 10
    notional_sol: float = 0.1
    fee: float = 0.0125
    entry_slippage_bps: float = 0.0
    exit_slippage_bps: float = 0.0


def simulate_exit(
    *,
    entry_px: float,
    entry_ts: int,
    marks: Sequence[tuple[int, float]],
    horizon_ms: int,
    tick_ms: int,
    freshness_ms: int,
    fee: float,
    notional_sol: float,
    stop_pct: float | None = None,
    entry_slippage_bps: float = 0.0,
    exit_slippage_bps: float = 0.0,
) -> dict[str, Any]:
    """Price one trade, optionally stopping out at ``-stop_pct``.

    ``stop_pct`` is a fraction (0.25 = -25 %). ``None`` disables the stop. The
    stop compares the raw mark to the raw entry print, like the lane; slippage
    and fees are applied afterwards so the trigger is not moved by costs.
    """
    if entry_px <= 0:
        raise ValueError("entry_px must be positive")
    deadline = entry_ts + horizon_ms
    entry_eff = entry_px * (1.0 + entry_slippage_bps / 10_000.0)

    exit_px: float | None = None
    exit_ts = deadline
    reason = "horizon"

    if stop_pct is not None and stop_pct > 0:
        next_eval = entry_ts + tick_ms
        for ts, px in marks:
            if ts > deadline:
                break
            if ts < next_eval:
                continue
            next_eval = ts + tick_ms
            if px / entry_px - 1.0 <= -stop_pct:
                exit_px = px
                exit_ts = ts
                reason = "stop"
                break

    if exit_px is None:
        exit_px = pick_exit_price(marks, deadline, freshness_ms=freshness_ms)
        if exit_px is None:
            reason = "write_off"

    exit_eff = (
        exit_px * (1.0 - exit_slippage_bps / 10_000.0)
        if exit_px is not None
        else None
    )
    ret, pnl = trade_return(
        entry_eff, exit_eff, fee=fee, notional_sol=notional_sol
    )
    gross = (
        exit_eff / entry_eff - 1.0 if exit_eff is not None else -1.0
    )
    return {
        "exit_px": exit_px,
        "exit_ts": exit_ts,
        "exit_reason": reason,
        "holding_ms": max(0, exit_ts - entry_ts),
        "return_pct": ret,
        "gross_return": gross,
        "pnl_sol": pnl,
    }


def _fee_pnl(gross_return: float, fee: float, notional_sol: float) -> float:
    return notional_sol * (
        (1.0 + gross_return) * (1.0 - fee) / (1.0 + fee) - 1.0
    )


def summarize(rows: Sequence[dict[str, Any]], fee: float) -> dict[str, Any]:
    """Aggregate closed trades at one fee level."""
    n = len(rows)
    if n == 0:
        return {"closed": 0, "pnl_sol": 0.0}
    pnls = [float(r["pnl_sol"]) for r in rows]
    rets = [float(r["return_pct"]) for r in rows]
    wins = sum(1 for p in pnls if p > 0)
    gains = sum(p for p in pnls if p > 0)
    losses = -sum(p for p in pnls if p < 0)
    ordered = sorted(rets)

    def quantile(q: float) -> float:
        return ordered[min(len(ordered) - 1, max(0, int(q * len(ordered))))]

    stopped = [r for r in rows if r["exit_reason"] == "stop"]
    return {
        "closed": n,
        "pnl_sol": round(sum(pnls), 6),
        "win_rate": round(wins / n, 4),
        "profit_factor": round(gains / losses, 4) if losses > 0 else None,
        "median_return": round(statistics.median(rets), 6),
        "p10_return": round(quantile(0.10), 6),
        "p90_return": round(quantile(0.90), 6),
        "tail40": round(sum(1 for r in rets if r <= -0.40) / n, 4),
        "crash60": round(sum(1 for r in rets if r <= -0.60) / n, 4),
        "stopped": len(stopped),
        "stopped_winners": sum(
            1 for r in stopped if float(r.get("horizon_pnl_sol") or 0.0) > 0
        ),
        "delta_vs_horizon_sol": round(
            sum(pnls) - sum(float(r["horizon_pnl_sol"]) for r in rows), 6
        ),
        "fee": fee,
    }


def iter_events(paths: Iterable[Path]) -> Iterator[dict[str, Any]]:
    """Yield JSON objects from the given files, in path order."""
    import io

    for path in paths:
        if path.name.endswith(".zst"):
            try:
                import zstandard
            except ImportError as exc:  # pragma: no cover
                raise SystemExit(
                    "reading .zst needs zstandard: uv add zstandard"
                ) from exc
            with path.open("rb") as handle:
                reader = zstandard.ZstdDecompressor().stream_reader(
                    handle, read_across_frames=True
                )
                for line in io.BufferedReader(reader, buffer_size=1 << 20):
                    if not line.strip():
                        continue
                    try:
                        yield _loads(line)
                    except Exception:
                        continue
        else:
            with path.open("rb") as handle:
                for line in handle:
                    if not line.strip():
                        continue
                    try:
                        yield _loads(line)
                    except Exception:
                        continue


def expand_sources(sources: Sequence[str]) -> list[Path]:
    files: list[Path] = []
    for raw in sources:
        path = Path(raw)
        if path.is_dir():
            found = sorted(path.glob("*.jsonl.zst"))
            if not found:
                found = sorted(path.glob("*.jsonl"))
            if not found:
                raise SystemExit(f"no archive files under {path}")
            files.extend(found)
        elif path.is_file():
            files.append(path)
        else:
            raise SystemExit(f"no such source: {path}")
    return files


def replay(
    events: Iterable[dict[str, Any]],
    config: StudyConfig,
    *,
    max_events: int = 0,
) -> dict[str, Any]:
    """Run the v8 entry rule over a stream and return closed entry records."""
    pending: dict[str, Pending] = {}
    open_positions: dict[str, Open] = {}
    entries: list[Open] = []
    skips: Counter[str] = Counter()
    censored = 0
    last_ts = 0
    seen = 0

    def finalize(position: Open) -> None:
        entries.append(position)
        open_positions.pop(position.mint, None)

    def close_due(now_ms: int) -> None:
        for position in list(open_positions.values()):
            if position.deadline_ts <= now_ms:
                finalize(position)

    for event in events:
        seen += 1
        if max_events and seen > max_events:
            break
        if not isinstance(event, dict):
            continue
        action = event.get("action")
        if action not in ("migrate", "buy", "sell"):
            continue
        ts = event.get("timestamp")
        if not isinstance(ts, int):
            continue
        last_ts = max(last_ts, ts)

        mint = event.get("mint")
        if not mint:
            continue

        if action in ("buy", "sell"):
            position = open_positions.get(mint)
            if position is not None:
                px = to_float(event.get("priceSol"))
                if px is not None and px > 0:
                    event_pool_id = str(event.get("poolId") or "").strip()
                    if not event_pool_id:
                        position.unknown_pool_prints += 1
                    elif event_pool_id != position.pool_id:
                        position.foreign_prints += 1
                    else:
                        position.marks.append((ts, px))
            close_due(ts)

        if action == "migrate":
            liquidity = to_float(event.get("quoteInPool"))
            quote_mint = event.get("quoteMint")
            if quote_mint != WSOL_MINT:
                skips["non_wsol_quote"] += 1
                continue
            if not is_liquidity_candidate(
                liquidity,
                str(event.get("pool") or ""),
                min_liquidity_sol=config.min_liquidity_sol,
                allowed_pools=config.allowed_pools,
                quote_mint=quote_mint,
            ):
                skips["liquidity_or_pool"] += 1
                continue
            pool_id = str(event.get("poolId") or "").strip()
            if not pool_id:
                skips["missing_pool_id"] += 1
                continue
            if mint in open_positions or mint in pending:
                skips["already_open"] += 1
                continue
            if len(open_positions) + len(pending) >= config.max_open:
                skips["max_open"] += 1
                continue
            trigger_ts = int(ts)
            pending[mint] = Pending(
                mint=mint,
                trigger_ts=trigger_ts,
                expires_ts=trigger_ts + config.entry_window_ms,
                liquidity_sol=float(liquidity or 0.0),
                pool=str(event.get("pool") or ""),
                mcap_sol=to_float(event.get("marketCapSol")),
                quote_mint=str(quote_mint),
                pool_id=pool_id,
            )
            continue

        if action != "buy":
            continue
        waiting = pending.get(mint)
        if waiting is None:
            continue
        event_pool_id = str(event.get("poolId") or "").strip()
        if not event_pool_id:
            skips["entry_unknown_pool_print"] += 1
            continue
        if event_pool_id != waiting.pool_id:
            skips["entry_foreign_pool_print"] += 1
            continue
        deadline = waiting.trigger_ts + config.entry_deadline_ms
        if ts > deadline or ts > waiting.expires_ts:
            pending.pop(mint, None)
            skips["entry_window_expired"] += 1
            continue
        notional = canonical_notional_sol(event)
        px = to_float(event.get("priceSol"))
        if notional is None or px is None or px <= 0:
            continue
        if notional < config.min_notional_sol:
            continue
        if notional < config.min_first_print_sol:
            pending.pop(mint, None)
            skips["first_print_too_small"] += 1
            continue
        pending.pop(mint, None)
        open_positions[mint] = Open(
            mint=mint,
            trigger_ts=waiting.trigger_ts,
            entry_ts=ts,
            entry_px=px,
            liquidity_sol=waiting.liquidity_sol,
            pool=waiting.pool,
            mcap_sol=waiting.mcap_sol,
            delay_ms=ts - waiting.trigger_ts,
            first_print_sol=notional,
            marks=[(ts, px)],
            horizon_ms=config.horizon_ms,
            first_print_signer=(
                str(event.get("txSigner")) if event.get("txSigner") else None
            ),
            pool_id=waiting.pool_id,
        )

    close_due(last_ts)
    censored = len(open_positions)
    return {
        "entries": entries,
        "skips": dict(sorted(skips.items())),
        "censored": censored,
        "events": seen,
        "last_ts": last_ts,
    }


def build_rows(
    entries: Sequence[Open],
    config: StudyConfig,
    stops: Sequence[float | None],
    *,
    shadow_fee: float | None = None,
) -> list[dict[str, Any]]:
    """One row per (entry, stop level), with the horizon fixed point attached."""
    rows: list[dict[str, Any]] = []
    for position in entries:
        marks = position.marks
        baseline = simulate_exit(
            entry_px=position.entry_px,
            entry_ts=position.entry_ts,
            marks=marks,
            horizon_ms=config.horizon_ms,
            tick_ms=config.tick_ms,
            freshness_ms=config.freshness_ms,
            fee=config.fee,
            notional_sol=config.notional_sol,
            stop_pct=None,
            entry_slippage_bps=config.entry_slippage_bps,
            exit_slippage_bps=config.exit_slippage_bps,
        )
        for stop in stops:
            result = (
                baseline
                if stop is None
                else simulate_exit(
                    entry_px=position.entry_px,
                    entry_ts=position.entry_ts,
                    marks=marks,
                    horizon_ms=config.horizon_ms,
                    tick_ms=config.tick_ms,
                    freshness_ms=config.freshness_ms,
                    fee=config.fee,
                    notional_sol=config.notional_sol,
                    stop_pct=stop,
                    entry_slippage_bps=config.entry_slippage_bps,
                    exit_slippage_bps=config.exit_slippage_bps,
                )
            )
            row = {
                "mint": position.mint,
                "trigger_ts": position.trigger_ts,
                "entry_ts": position.entry_ts,
                "entry_px": position.entry_px,
                "liquidity_sol": position.liquidity_sol,
                "pool": position.pool,
                "pool_id": position.pool_id,
                "mcap_sol": position.mcap_sol,
                "delay_ms": position.delay_ms,
                "first_print_sol": position.first_print_sol,
                "marks_n": len(marks),
                "foreign_prints": position.foreign_prints,
                "unknown_pool_prints": position.unknown_pool_prints,
                "stop_pct": stop,
                **result,
                "horizon_pnl_sol": baseline["pnl_sol"],
                "horizon_return": baseline["return_pct"],
            }
            if shadow_fee is not None:
                row["shadow_pnl_sol"] = _fee_pnl(
                    result["gross_return"], shadow_fee, config.notional_sol
                )
            rows.append(row)
    return rows


def _fmt(value: Any, digits: int = 3) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--sources",
        nargs="+",
        required=True,
        help="archive day directories or .jsonl(.zst) files, in time order",
    )
    parser.add_argument(
        "--stops",
        default="0,0.15,0.25,0.35,0.40,0.50",
        help="comma-separated stop fractions; 0 means horizon-only",
    )
    parser.add_argument("--out", type=Path, default=Path("output/studies/v9_stop"))
    parser.add_argument("--min-liquidity-sol", type=float, default=30.0)
    parser.add_argument("--allowed-pools", default="pump-amm")
    parser.add_argument("--entry-deadline-ms", type=int, default=150)
    parser.add_argument("--min-first-print-sol", type=float, default=0.5)
    parser.add_argument("--horizon-s", type=float, default=30.0)
    parser.add_argument("--tick-ms", type=int, default=250)
    parser.add_argument("--freshness-ms", type=int, default=60_000)
    parser.add_argument("--max-open", type=int, default=10)
    parser.add_argument("--notional-sol", type=float, default=0.1)
    parser.add_argument("--fee", type=float, default=0.0125)
    parser.add_argument("--shadow-fee", type=float, default=None)
    parser.add_argument("--entry-slippage-bps", type=float, default=0.0)
    parser.add_argument("--exit-slippage-bps", type=float, default=0.0)
    parser.add_argument(
        "--max-events",
        type=int,
        default=0,
        help="stop after N events (smoke tests)",
    )
    args = parser.parse_args(argv)

    stops: list[float | None] = []
    for token in str(args.stops).split(","):
        token = token.strip()
        if not token:
            continue
        value = float(token)
        stops.append(None if value <= 0 else value)
    if None not in stops:
        stops.insert(0, None)

    config = StudyConfig(
        min_liquidity_sol=args.min_liquidity_sol,
        allowed_pools=frozenset(
            item.strip()
            for item in str(args.allowed_pools).split(",")
            if item.strip()
        ),
        entry_deadline_ms=args.entry_deadline_ms,
        min_first_print_sol=args.min_first_print_sol,
        horizon_ms=int(args.horizon_s * 1000),
        tick_ms=args.tick_ms,
        freshness_ms=args.freshness_ms,
        max_open=args.max_open,
        notional_sol=args.notional_sol,
        fee=args.fee,
        entry_slippage_bps=args.entry_slippage_bps,
        exit_slippage_bps=args.exit_slippage_bps,
    )

    files = expand_sources(args.sources)
    print(f"sources: {len(files)} file(s)")
    replayed = replay(
        iter_events(files), config, max_events=args.max_events
    )
    entries = replayed["entries"]
    print(
        f"events {replayed['events']} · entries {len(entries)} · "
        f"censored {replayed['censored']} · skips {replayed['skips']}"
    )

    rows = build_rows(entries, config, stops, shadow_fee=args.shadow_fee)
    by_stop: dict[float | None, list[dict[str, Any]]] = {}
    for row in rows:
        by_stop.setdefault(row["stop_pct"], []).append(row)

    variants: list[dict[str, Any]] = []
    for stop in stops:
        variant_rows = by_stop.get(stop, [])
        block = {
            "stop_pct": stop,
            "stats": summarize(variant_rows, config.fee),
        }
        if args.shadow_fee is not None:
            shadow_pnls = [float(r["shadow_pnl_sol"]) for r in variant_rows]
            shadow_wins = sum(1 for p in shadow_pnls if p > 0)
            gains = sum(p for p in shadow_pnls if p > 0)
            losses = -sum(p for p in shadow_pnls if p < 0)
            block["shadow"] = {
                "fee": args.shadow_fee,
                "pnl_sol": round(sum(shadow_pnls), 6),
                "win_rate": round(shadow_wins / len(shadow_pnls), 4)
                if shadow_pnls
                else None,
                "profit_factor": round(gains / losses, 4)
                if losses > 0
                else None,
            }
        variants.append(block)

    config_dict = asdict(config)
    config_dict["allowed_pools"] = sorted(config_dict["allowed_pools"])
    summary = {
        "kind": "v9_stop_study",
        "config": config_dict,
        "sources": [str(path) for path in files],
        "events": replayed["events"],
        "entries": len(entries),
        "censored": replayed["censored"],
        "skips": replayed["skips"],
        "variants": variants,
    }
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "summary.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
    with (args.out / "trades.jsonl").open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, default=str) + "\n")

    header = (
        f"{'stop':>6} {'n':>4} {'pnl':>9} {'PF':>6} {'win':>6} "
        f"{'med':>7} {'p10':>7} {'tail40':>7} {'crash60':>8} "
        f"{'stopped':>7} {'clipW':>6} {'delta':>9}"
    )
    print(header)
    for block in variants:
        stats = block["stats"]
        stop = block["stop_pct"]
        label = "off" if stop is None else f"-{stop * 100:.0f}%"
        if not stats.get("closed"):
            print(f"{label:>6} {'0':>4}")
            continue
        print(
            f"{label:>6} {stats['closed']:>4} {stats['pnl_sol']:>9.4f} "
            f"{_fmt(stats['profit_factor']):>6} "
            f"{stats['win_rate'] * 100:>5.1f}% "
            f"{stats['median_return'] * 100:>6.1f}% "
            f"{stats['p10_return'] * 100:>6.1f}% "
            f"{stats['tail40'] * 100:>6.1f}% "
            f"{stats['crash60'] * 100:>7.1f}% "
            f"{stats['stopped']:>7} "
            f"{stats['stopped_winners']:>6} "
            f"{stats['delta_vs_horizon_sol']:>9.4f}"
        )
    print(f"wrote {args.out / 'summary.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
