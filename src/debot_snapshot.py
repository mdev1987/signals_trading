"""Read-only snapshots of Debot's per-token market detail, for research only.

This is measurement infrastructure. It never signs, never broadcasts, never
imports ``paper_bot``, and never changes a gate, threshold, or bot behaviour.
It answers one question that the lane cannot answer from its own cards: what
did an *independent* market view say about a token at the moment the scanner
entered it?

Endpoints used (verified 2026-12-01, unauthenticated):

* ``GET /api/dashboard/token/detail?chain=solana&token=<mint>`` -> price,
  liquidity, holders, volume, buy/sell counts, top-10 concentration, dev
  position and safety flags. This is the only endpoint that covers the
  scanner's universe (measured: 0 of 156 Stage A mints appear in the
  community rank or heatmap feeds).
* ``GET /api/community/signal/channel/activity/rank`` -> community/smart-wallet
  ranking. Captured whole, for inspection only; it is not joinable.
* ``GET /api/community/signal/channel/heatmap`` -> community signal buckets.
  Captured whole, for inspection only; it is not joinable.

Design constraints:

* Append-only JSONL, one record per attempt. A failure is an ``error`` record,
  never a silent skip.
* Point-in-time honesty: every record carries ``captured_at_ms`` and, for an
  entry, ``entry_ts_ms`` and ``lag_ms``. A record is ``pit`` only when the
  snapshot was taken within ``--pit-max-lag-ms`` of the entry. Late snapshots
  are refused by default (``--include-late`` to opt in) because they would be
  look-ahead data masquerading as an entry feature.
* Dedupe by mint: the first snapshot wins, so a restart cannot overwrite a
  PIT observation with a later one.
* No credentials are read or written.

Examples::

    # snapshot a few mints by hand
    env PYTHONPATH=src .venv/bin/python src/debot_snapshot.py \\
        --mint <mint> --out /tmp/opencode/debot

    # follow a live paper run and snapshot every new entry within ~2 s
    env PYTHONPATH=src .venv/bin/python src/debot_snapshot.py \\
        --run-dir output/paper/live_YYYYMMDD_HHMMSS --follow \\
        --out output/debot

    # inspect the community feeds once (not joinable to the scanner)
    env PYTHONPATH=src .venv/bin/python src/debot_snapshot.py --rank
    env PYTHONPATH=src .venv/bin/python src/debot_snapshot.py --heatmap
"""

from __future__ import annotations

import argparse
import json
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

BASE_URL = "https://debot.ai/api"
DETAIL_PATH = "/dashboard/token/detail"
RANK_PATH = "/community/signal/channel/activity/rank"
HEATMAP_PATH = "/community/signal/channel/heatmap"

EXPERIMENT = "debot_token_snapshot_v1"
SNAPSHOTS_FILE = "snapshots.jsonl"
RANK_FILE = "rank.jsonl"
HEATMAP_FILE = "heatmap.jsonl"

DEFAULT_PIT_MAX_LAG_MS = 60_000
DEFAULT_TIMEOUT_S = 15.0
USER_AGENT = "signals-trading-research/0.1 (read-only)"


class SnapshotError(RuntimeError):
    """A fetch or payload problem that should become an ``error`` record."""


def now_ms() -> int:
    """Wall-clock milliseconds, the only clock used for record timestamps."""
    return int(time.time() * 1000)


def _iso(ms: int | None) -> str | None:
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000.0, UTC).isoformat()


def http_get_json(
    url: str,
    timeout: float = DEFAULT_TIMEOUT_S,
    *,
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """GET ``url`` and decode JSON. One call, one retry-free attempt.

    The caller retries by running again; a crash must never take the identity
    of a successful observation. ``opener`` is injectable for tests.
    """
    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    try:
        if opener is not None:
            with opener(request, timeout=timeout) as response:  # type: ignore[operator]
                raw = response.read()
        else:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise SnapshotError(f"request failed: {exc}") from exc
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SnapshotError(f"invalid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise SnapshotError("unexpected payload: not an object")
    if payload.get("code") not in (0, None):
        message = payload.get("message_en") or payload.get("description") or "api error"
        raise SnapshotError(f"api code={payload.get('code')}: {message}")
    return payload


def _pick(*values: Any) -> Any:
    for value in values:
        if value is not None:
            return value
    return None


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> int | None:
    number = _num(value)
    return None if number is None else int(number)


def compact_detail(payload: dict[str, Any]) -> dict[str, Any]:
    """Reduce ``token/detail`` to the fields worth keeping, verbatim.

    Percentages stay as fractions (``0.23`` means ``+23 %``), matching the
    repository's ``return_pct`` convention.
    """
    data = payload.get("data") or {}
    token = data.get("token") or {}
    meta = token.get("meta") or {}
    social = token.get("social") or {}
    pair = data.get("pair") or {}
    metrics = data.get("market_metrics") or {}
    hour = (metrics.get("metrics") or {}).get("1h") or {}
    top10 = data.get("top10_position") or {}
    dev = data.get("dev_info") or {}
    safe = data.get("safe_info") or {}
    solana_safe = safe.get("solana") or {}
    meme = data.get("meme_progress") or {}
    pools = (data.get("pools") or {}).get("list") or []
    ranked_pools = sorted(
        pools, key=lambda pool: _num(pool.get("liquidity")) or 0.0, reverse=True
    )
    top_pool = ranked_pools[0] if ranked_pools else {}
    tags = token.get("tags")
    return {
        "symbol": meta.get("symbol"),
        "name": meta.get("name"),
        "launchpad": meta.get("launchpad") or pair.get("launchpad") or None,
        "creation_ts": _int(meta.get("creation_timestamp")),
        "price": _pick(_num(metrics.get("price")), _num(pair.get("price")), _num(meta.get("price"))),
        "mkt_cap": _pick(_num(metrics.get("mkt_cap")), _num(token.get("market", {}).get("market_cap"))),
        "fdv": _num(metrics.get("fdv")),
        "liquidity": _num(metrics.get("liquidity")),
        "total_liquidity": _num(metrics.get("total_liquidity")),
        "holders": _int(metrics.get("holders")),
        "tx_fees": _num(metrics.get("tx_fees")),
        "volume_total": _pick(_num(pair.get("volume")), _num(pair.get("totalVolume"))),
        "volume_1h": _num(pair.get("volume1h")),
        "volume_24h": _num(pair.get("volume24h")),
        "buys_1h": _int(pair.get("buyTimes1h")),
        "sells_1h": _int(pair.get("sellTimes1h")),
        "buy_wallets_1h": _int(hour.get("buy_wallets")),
        "sell_wallets_1h": _int(hour.get("sell_wallets")),
        "percent_1m": _num(pair.get("percent1m")),
        "percent_5m": _num(pair.get("percent5m")),
        "percent_1h": _num(pair.get("percent1h")),
        "percent_24h": _num(pair.get("percent24h")),
        "top10_position": _num(top10.get("top10_position")),
        "top10_holders": len(top10.get("top10_holders") or []),
        "dev_developer": dev.get("developer") or None,
        "dev_position_clear": dev.get("position_clear"),
        "dev_position_decrease": dev.get("position_decrease"),
        "dev_position_increase": dev.get("position_increase"),
        "is_mint_abandoned": solana_safe.get("is_mint_abandoned"),
        "is_block_address": solana_safe.get("is_block_address"),
        "debot_trust": safe.get("debot_trust"),
        "meme_progress": _num(meme.get("meme_progress")),
        "is_launched": meme.get("is_launched"),
        "pool_count": len(pools),
        "top_pool_dex": top_pool.get("dex_name"),
        "top_pool_liquidity": _num(top_pool.get("liquidity")),
        "tags": list(tags) if isinstance(tags, list) else [],
        "has_twitter": bool(social.get("twitter")),
        "metrics_update_ts": _int(metrics.get("update_time")),
        "pair_update_ts": _int(pair.get("lastUpdateTime")),
        "api_update_ts": _int(metrics.get("update_time")) or _int(pair.get("lastUpdateTime")),
    }


def build_snapshot(
    payload: dict[str, Any],
    *,
    mint: str,
    source: str,
    captured_at_ms: int,
    entry_ts_ms: int | None = None,
    signal_ts_ms: int | None = None,
    pit_max_lag_ms: int = DEFAULT_PIT_MAX_LAG_MS,
    keep_raw: bool = False,
) -> dict[str, Any]:
    """Build one append-only ``snapshot`` record."""
    detail = compact_detail(payload)
    lag_ms = None
    pit = None
    if entry_ts_ms is not None:
        lag_ms = captured_at_ms - entry_ts_ms
        pit = lag_ms <= pit_max_lag_ms
    api_update_ts = detail.get("api_update_ts")
    api_age_ms = None if api_update_ts is None else captured_at_ms - api_update_ts * 1000
    record: dict[str, Any] = {
        "record_type": "snapshot",
        "experiment": EXPERIMENT,
        "captured_at_ms": captured_at_ms,
        "captured_at": _iso(captured_at_ms),
        "source": source,
        "mint": mint,
        "entry_ts_ms": entry_ts_ms,
        "signal_ts_ms": signal_ts_ms,
        "lag_ms": lag_ms,
        "pit": pit,
        "pit_max_lag_ms": pit_max_lag_ms,
        "api_age_ms": api_age_ms,
    }
    record.update(detail)
    if keep_raw:
        record["raw"] = payload.get("data")
    return record


def _append_jsonl(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, separators=(",", ":"), default=str)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")
        handle.flush()


def seen_snapshot_mints(path: Path) -> set[str]:
    """Mints already captured, so a restart never overwrites a PIT record."""
    seen: set[str] = set()
    if not path.exists():
        return seen
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if record.get("record_type") != "snapshot":
                continue
            mint = record.get("mint")
            if isinstance(mint, str) and mint:
                seen.add(mint)
    return seen


def read_entry_rows(run_dir: Path) -> list[dict[str, Any]]:
    """Read ``entries.jsonl`` in order, first occurrence of each mint wins."""
    path = run_dir / "entries.jsonl"
    if not path.exists():
        raise SnapshotError(f"no entries.jsonl in {run_dir}")
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            mint = entry.get("mint")
            if not isinstance(mint, str) or not mint or mint in seen:
                continue
            seen.add(mint)
            rows.append(
                {
                    "mint": mint,
                    "entry_ts_ms": _int(entry.get("entry_ts_ms")),
                    "signal_ts_ms": _int(entry.get("signal_ts_ms")),
                }
            )
    return rows


def read_mints_file(path: Path) -> list[str]:
    mints: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            mints.append(line)
    return list(dict.fromkeys(mints))


def _detail_url(base_url: str, mint: str) -> str:
    return f"{base_url}{DETAIL_PATH}?chain=solana&token={mint}"


def capture_mint(
    mint: str,
    *,
    out_dir: Path,
    source: str,
    entry_ts_ms: int | None = None,
    signal_ts_ms: int | None = None,
    pit_max_lag_ms: int = DEFAULT_PIT_MAX_LAG_MS,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    keep_raw: bool = False,
    base_url: str = BASE_URL,
    clock: Callable[[], int] = now_ms,
) -> dict[str, Any]:
    """Fetch and append one mint snapshot. An error is recorded, not raised."""
    captured_at_ms = clock()
    snapshots_path = out_dir / SNAPSHOTS_FILE
    try:
        payload = http_get_json(_detail_url(base_url, mint), timeout=timeout_s)
        record = build_snapshot(
            payload,
            mint=mint,
            source=source,
            captured_at_ms=captured_at_ms,
            entry_ts_ms=entry_ts_ms,
            signal_ts_ms=signal_ts_ms,
            pit_max_lag_ms=pit_max_lag_ms,
            keep_raw=keep_raw,
        )
    except SnapshotError as exc:
        record = {
            "record_type": "error",
            "experiment": EXPERIMENT,
            "captured_at_ms": captured_at_ms,
            "captured_at": _iso(captured_at_ms),
            "source": source,
            "mint": mint,
            "entry_ts_ms": entry_ts_ms,
            "signal_ts_ms": signal_ts_ms,
            "reason": str(exc),
        }
    _append_jsonl(snapshots_path, record)
    return record


def capture_rank(
    *,
    out_dir: Path,
    limit: int = 200,
    duration: str = "5m",
    chain: str = "solana",
    timeout_s: float = DEFAULT_TIMEOUT_S,
    base_url: str = BASE_URL,
    clock: Callable[[], int] = now_ms,
) -> dict[str, Any]:
    """Capture one community activity-rank snapshot (not joinable to the lane)."""
    url = (
        f"{base_url}{RANK_PATH}?chain={chain}&limit={int(limit)}&duration={duration}"
    )
    captured_at_ms = clock()
    try:
        payload = http_get_json(url, timeout=timeout_s)
    except SnapshotError as exc:
        record = {
            "record_type": "error",
            "experiment": EXPERIMENT,
            "target": "rank",
            "captured_at_ms": captured_at_ms,
            "reason": str(exc),
        }
        _append_jsonl(out_dir / RANK_FILE, record)
        return record
    rows = []
    for item in payload.get("data") or []:
        market = item.get("market_info") or {}
        pool = item.get("pair_summary_info") or {}
        rows.append(
            {
                "mint": item.get("address"),
                "symbol": item.get("symbol"),
                "launchpad": item.get("launchpad"),
                "activity_score": _num(item.get("activity_score")),
                "token_tier": item.get("token_tier"),
                "smart_wallet_online_count": _int(item.get("smart_wallet_online_count")),
                "smart_wallet_total_count": _int(item.get("smart_wallet_total_count")),
                "max_price_gain": _num(item.get("max_price_gain")),
                "liquidity": _num(pool.get("liquidity")),
                "mkt_cap": _num(market.get("mkt_cap")),
                "holders": _int(market.get("holders")),
                "volume": _num(market.get("volume")),
                "swaps": _int(market.get("swaps")),
                "buys": _int(market.get("buys")),
                "sells": _int(market.get("sells")),
                "uniq_wallet_swaps": _int(market.get("uniq_wallet_swaps")),
                "percent_5m": _num(market.get("percent_5m")),
                "percent_24h": _num(market.get("percent_24h")),
                "tags": item.get("tags") or [],
            }
        )
    record = {
        "record_type": "rank",
        "experiment": EXPERIMENT,
        "captured_at_ms": captured_at_ms,
        "captured_at": _iso(captured_at_ms),
        "chain": chain,
        "duration": duration,
        "limit": limit,
        "rows": rows,
    }
    _append_jsonl(out_dir / RANK_FILE, record)
    return record


def capture_heatmap(
    *,
    out_dir: Path,
    chain: str = "solana",
    timeout_s: float = DEFAULT_TIMEOUT_S,
    base_url: str = BASE_URL,
    clock: Callable[[], int] = now_ms,
) -> dict[str, Any]:
    """Capture one community signal-heatmap snapshot (not joinable to the lane)."""
    url = f"{base_url}{HEATMAP_PATH}?chain={chain}"
    captured_at_ms = clock()
    try:
        payload = http_get_json(url, timeout=timeout_s)
    except SnapshotError as exc:
        record = {
            "record_type": "error",
            "experiment": EXPERIMENT,
            "target": "heatmap",
            "captured_at_ms": captured_at_ms,
            "reason": str(exc),
        }
        _append_jsonl(out_dir / HEATMAP_FILE, record)
        return record
    data = payload.get("data") or {}
    signals = data.get("meta", {}).get("signals") or {}
    tokens = []
    for mint, info in signals.items():
        tokens.append(
            {
                "mint": mint,
                "signal_count": _int(info.get("signal_count")),
                "first_time": _int(info.get("first_time")),
                "first_price": _num(info.get("first_price")),
                "max_price": _num(info.get("max_price")),
                "max_price_gain": _num(info.get("max_price_gain")),
                "token_level": info.get("token_level"),
            }
        )
    buckets = [
        {
            "time": _int(bucket.get("time")),
            "wallet_count": _int(bucket.get("wallet_count")),
            "trade_volume": _num(bucket.get("trade_volume")),
            "tokens": bucket.get("tokens") or [],
        }
        for bucket in data.get("heatmap") or []
    ]
    record = {
        "record_type": "heatmap",
        "experiment": EXPERIMENT,
        "captured_at_ms": captured_at_ms,
        "captured_at": _iso(captured_at_ms),
        "chain": chain,
        "tokens": tokens,
        "buckets": buckets,
    }
    _append_jsonl(out_dir / HEATMAP_FILE, record)
    return record


def follow_entries(
    run_dir: Path,
    *,
    out_dir: Path,
    interval_s: float = 2.0,
    cycles: int = 0,
    pit_max_lag_ms: int = DEFAULT_PIT_MAX_LAG_MS,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    keep_raw: bool = False,
    base_url: str = BASE_URL,
    clock: Callable[[], int] = now_ms,
    sleep: Callable[[float], None] = time.sleep,
    on_record: Callable[[dict[str, Any]], None] | None = None,
) -> int:
    """Tail ``entries.jsonl`` and snapshot each new mint within ~``interval_s``.

    Returns the number of new snapshots written. ``cycles=0`` loops forever.
    """
    snapshots_path = out_dir / SNAPSHOTS_FILE
    seen = seen_snapshot_mints(snapshots_path)
    started_at_ms = clock()
    entries_at_start = (
        len(read_entry_rows(run_dir)) if (run_dir / "entries.jsonl").exists() else 0
    )
    _append_jsonl(
        snapshots_path,
        {
            "record_type": "watcher",
            "experiment": EXPERIMENT,
            "captured_at_ms": started_at_ms,
            "captured_at": _iso(started_at_ms),
            "run_dir": str(run_dir),
            "interval_s": interval_s,
            "pit_max_lag_ms": pit_max_lag_ms,
            "entries_seen": entries_at_start,
            "note": "entry-time capture only; late snapshots are skipped",
        },
    )
    written = 0
    completed = 0
    while True:
        for row in read_entry_rows(run_dir):
            mint = row["mint"]
            if mint in seen:
                continue
            entry_ts_ms = row["entry_ts_ms"]
            if entry_ts_ms is not None and clock() - entry_ts_ms > pit_max_lag_ms:
                # Added after the freshness window (for example a restart after
                # downtime). Never relabel a late look as a PIT observation.
                seen.add(mint)
                continue
            record = capture_mint(
                mint,
                out_dir=out_dir,
                source="entry",
                entry_ts_ms=entry_ts_ms,
                signal_ts_ms=row["signal_ts_ms"],
                pit_max_lag_ms=pit_max_lag_ms,
                timeout_s=timeout_s,
                keep_raw=keep_raw,
                base_url=base_url,
                clock=clock,
            )
            seen.add(mint)
            written += 1
            if on_record is not None:
                on_record(record)
        completed += 1
        if cycles and completed >= cycles:
            return written
        sleep(interval_s)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Read-only Debot snapshots for research (never trades).",
    )
    parser.add_argument("--mint", action="append", default=[], help="mint to snapshot (repeatable)")
    parser.add_argument("--mints-file", type=Path, help="file with one mint per line")
    parser.add_argument("--run-dir", type=Path, help="paper run dir containing entries.jsonl")
    parser.add_argument(
        "--follow",
        action="store_true",
        help="tail --run-dir and snapshot each new entry (needs --run-dir)",
    )
    parser.add_argument("--rank", action="store_true", help="capture the community activity rank")
    parser.add_argument("--heatmap", action="store_true", help="capture the community signal heatmap")
    parser.add_argument("--out", type=Path, default=Path("output/debot"), help="output directory")
    parser.add_argument("--interval", type=float, default=2.0, help="follow poll seconds")
    parser.add_argument("--cycles", type=int, default=0, help="follow cycles (0 = forever)")
    parser.add_argument("--limit", type=int, default=200, help="rank rows")
    parser.add_argument("--duration", choices=("1m", "5m"), default="5m", help="rank window")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_S)
    parser.add_argument("--pit-max-lag-ms", type=int, default=DEFAULT_PIT_MAX_LAG_MS)
    parser.add_argument(
        "--include-late",
        action="store_true",
        help="also snapshot entries older than the PIT window (marked pit=false)",
    )
    parser.add_argument("--raw", action="store_true", help="store the full API payload")
    parser.add_argument("--base-url", default=BASE_URL)
    parser.add_argument("--json", action="store_true", help="print a JSON summary")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not (args.mint or args.mints_file or args.run_dir or args.rank or args.heatmap):
        raise SystemExit("nothing to do: pass --mint, --mints-file, --run-dir, --rank or --heatmap")
    if args.follow and not args.run_dir:
        raise SystemExit("--follow requires --run-dir")
    if args.cycles < 0 or args.interval <= 0:
        raise SystemExit("--cycles must be >= 0 and --interval > 0")

    out_dir = args.out
    out_dir.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {"out": str(out_dir), "snapshots": 0, "errors": 0, "rank": 0, "heatmap": 0}
    seen = seen_snapshot_mints(out_dir / SNAPSHOTS_FILE)

    if args.rank:
        record = capture_rank(
            out_dir=out_dir,
            limit=args.limit,
            duration=args.duration,
            timeout_s=args.timeout,
            base_url=args.base_url,
        )
        summary["rank"] = len(record.get("rows") or [])
    if args.heatmap:
        record = capture_heatmap(
            out_dir=out_dir,
            timeout_s=args.timeout,
            base_url=args.base_url,
        )
        summary["heatmap"] = len(record.get("tokens") or [])

    if args.follow:
        summary["snapshots"] = follow_entries(
            args.run_dir,
            out_dir=out_dir,
            interval_s=args.interval,
            cycles=args.cycles,
            pit_max_lag_ms=args.pit_max_lag_ms,
            timeout_s=args.timeout,
            keep_raw=args.raw,
            base_url=args.base_url,
        )
    else:
        manual: list[str] = list(args.mint)
        if args.mints_file:
            manual.extend(read_mints_file(args.mints_file))
        for mint in dict.fromkeys(manual):
            if mint in seen:
                continue
            record = capture_mint(
                mint,
                out_dir=out_dir,
                source="manual",
                pit_max_lag_ms=args.pit_max_lag_ms,
                timeout_s=args.timeout,
                keep_raw=args.raw,
                base_url=args.base_url,
            )
            seen.add(mint)
            summary["snapshots"] += 1
            if record.get("record_type") == "error":
                summary["errors"] += 1
        if args.run_dir:
            for row in read_entry_rows(args.run_dir):
                mint = row["mint"]
                if mint in seen:
                    continue
                lag = None if row["entry_ts_ms"] is None else now_ms() - row["entry_ts_ms"]
                if lag is not None and lag > args.pit_max_lag_ms and not args.include_late:
                    seen.add(mint)
                    continue
                record = capture_mint(
                    mint,
                    out_dir=out_dir,
                    source="entry",
                    entry_ts_ms=row["entry_ts_ms"],
                    signal_ts_ms=row["signal_ts_ms"],
                    pit_max_lag_ms=args.pit_max_lag_ms,
                    timeout_s=args.timeout,
                    keep_raw=args.raw,
                    base_url=args.base_url,
                )
                seen.add(mint)
                summary["snapshots"] += 1
                if record.get("record_type") == "error":
                    summary["errors"] += 1

    if args.json:
        print(json.dumps(summary, indent=2, sort_keys=True))
    else:
        print(
            f"out={summary['out']} snapshots={summary['snapshots']} "
            f"errors={summary['errors']} rank_rows={summary['rank']} "
            f"heatmap_tokens={summary['heatmap']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
