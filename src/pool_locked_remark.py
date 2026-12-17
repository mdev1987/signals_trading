#!/usr/bin/env python3
"""Re-mark closed paper trades using only the selected migration pool.

The historical v8 lane (`stream_migrate_v8_directentry_20261213`) and the
pre-pool-id code did not save the migration's ``poolId`` on each position, and
their marks used every ``buy``/``sell`` print for the mint regardless of which
pool produced it. This tool adds the pool-locked read beside the recorded PnL:

* finds the migration event for each trade's ``(mint, trigger_ts)`` and fails
  closed when ``poolId`` is missing;
* checks that the accepted entry print itself came from that pool;
* marks the exit at the last print from the selected pool at or before the
  recorded ``exit_ts`` (the lane's horizon deadline), with the lane's freshness
  rule and fee/cap conventions;
* counts foreign-pool and unknown-pool prints during the holding window;
* also reproduces the unfiltered exit mark so extraction mismatches against the
  recorded trade row are visible.

It is a historical re-mark, not a strategy change and not an executable PnL
result. Nothing here touches a run directory. Output is a summary (and optional
JSONL detail rows).
"""

from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from stream_migrate_lane import WSOL_MINT, trade_return  # noqa: E402

try:
    import zstandard
except ImportError:  # pragma: no cover - zstandard is a project dependency
    zstandard = None  # type: ignore[assignment]

HOUR_MS = 3_600_000


def _to_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return None


def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return out if math.isfinite(out) else None


def load_trades(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            if not isinstance(row, dict):
                continue
            if _to_int(row.get("trigger_ts")) is None:
                continue
            if _to_int(row.get("entry_ts")) is None:
                continue
            if _to_int(row.get("exit_ts")) is None:
                continue
            if _to_float(row.get("entry_px")) is None:
                continue
            rows.append(row)
    return rows


def _run_parameters(run_dir: Path | None, *, default_notional: float) -> dict[str, float]:
    fee = 0.0125
    freshness_ms = 60_000.0
    notional = default_notional
    if run_dir is not None:
        state_path = run_dir / "state.json"
        if state_path.is_file():
            try:
                state = json.loads(state_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                state = {}
            config = state.get("config") if isinstance(state, dict) else None
            if isinstance(config, dict):
                fee = _to_float(config.get("fee")) or fee
                freshness_ms = _to_float(config.get("freshness_ms")) or freshness_ms
                notional = _to_float(config.get("notional_sol")) or notional
    return {
        "fee": fee,
        "freshness_ms": freshness_ms,
        "notional_sol": notional,
    }


def _make_contexts(trades: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    contexts: list[dict[str, Any]] = []
    for row in trades:
        contexts.append(
            {
                "trade": row,
                "mint": str(row.get("mint") or ""),
                "trigger_ts": int(row["trigger_ts"]),
                "entry_ts": int(row["entry_ts"]),
                "exit_ts": int(row["exit_ts"]),
                "entry_px": float(row["entry_px"]),
                "migration_found": False,
                "migration_pool_id": "",
                "prints": [],  # list[dict]
            }
        )
    return contexts


def _ingest_event(
    context: dict[str, Any],
    *,
    action: str | None,
    ts: int | None,
    px: float | None,
    pool_id: str,
    seq: int,
) -> None:
    if ts is None:
        return
    if action == "migrate":
        if ts == context["trigger_ts"]:
            context["migration_found"] = True
            if pool_id:
                context["migration_pool_id"] = pool_id
        return
    if action not in ("buy", "sell"):
        return
    if px is None or px <= 0:
        return
    if not (context["trigger_ts"] <= ts <= context["exit_ts"]):
        return
    context["prints"].append(
        {"ts": ts, "px": px, "action": action, "pool_id": pool_id, "seq": seq}
    )


def _event_from_line(line: bytes | str) -> dict[str, Any] | None:
    try:
        event = json.loads(line)
    except (TypeError, ValueError):
        return None
    if not isinstance(event, dict):
        return None
    action = event.get("action")
    if action not in ("migrate", "buy", "sell"):
        return None
    return event


def _hour_of(ts_ms: int) -> int:
    return ts_ms // HOUR_MS


def _date_from_hour(hour: int) -> str:
    return datetime.fromtimestamp(hour * 3600, tz=timezone.utc).strftime(
        "%Y-%m-%d_%H"
    )


def _parse_file_hour(path: Path) -> int | None:
    """Infer the UTC hour a replay file covers, when its name encodes one."""
    name = path.name
    stem = name
    for suffix in (".jsonl.zst", ".jsonl.zstd", ".jsonl", ".zst"):
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    # YYYY-MM-DD_HH or YYYY-MM-DD-HH, or day-dir/HH.jsonl.zst.
    match = re.fullmatch(r"(\d{4}-\d{2}-\d{2})[_-](\d{2})", stem)
    day = None
    hour_txt = None
    if match:
        day, hour_txt = match.group(1), match.group(2)
    else:
        match_h = re.fullmatch(r"(\d{2})", stem)
        match_d = re.fullmatch(r"(\d{4}-\d{2}-\d{2})", path.parent.name)
        if match_h and match_d:
            day, hour_txt = match_d.group(1), match_h.group(1)
    if day is None or hour_txt is None:
        return None
    try:
        dt = datetime.strptime(f"{day} {hour_txt}", "%Y-%m-%d %H").replace(
            tzinfo=timezone.utc
        )
    except ValueError:
        return None
    return int(dt.timestamp() // 3600)


def _contexts_for_hour(
    contexts: Sequence[dict[str, Any]], hour: int
) -> list[int]:
    start = hour * HOUR_MS
    end = start + HOUR_MS - 1
    return [
        index
        for index, context in enumerate(contexts)
        if context["trigger_ts"] <= end and context["exit_ts"] >= start
    ]


def _patterns_for_contexts(
    contexts: Sequence[dict[str, Any]],
    indices: Iterable[int],
) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    for index in indices:
        mint = contexts[index]["mint"]
        if mint:
            out[mint] = b'"mint":"' + mint.encode("utf-8") + b'"'
    return out


def _pipeline_lines(
    commands: Sequence[Sequence[str]], patterns: Sequence[bytes]
) -> Iterable[bytes]:
    """Run a shell-free pipeline ending in ``grep -F -f patterns``.

    ``commands`` are joined left-to-right with stdout pipes; the last grep
    filters the stream for target mints before Python ever parses a line.
    """
    pattern_file = tempfile.NamedTemporaryFile(
        mode="wb", prefix="remark_mints_", suffix=".txt", delete=False
    )
    try:
        for pattern in patterns:
            pattern_file.write(pattern + b"\n")
        pattern_file.close()
        procs: list[subprocess.Popen[bytes]] = []
        previous_stdout = None
        for command in commands:
            proc = subprocess.Popen(
                list(command),
                stdin=subprocess.DEVNULL if previous_stdout is None else previous_stdout,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            if previous_stdout is not None:
                previous_stdout.close()
            previous_stdout = proc.stdout
            procs.append(proc)
        grep = subprocess.Popen(
            ["grep", "-F", "-f", pattern_file.name],
            stdin=previous_stdout,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        if previous_stdout is not None:
            previous_stdout.close()
        completed = False
        try:
            assert grep.stdout is not None
            for line in grep.stdout:
                yield line
            completed = True
        finally:
            grep.stdout.close()
            grep_rc = grep.wait()
            proc_rcs: list[int] = []
            for proc in procs:
                if proc.stdout is not None:
                    proc.stdout.close()
                proc_rcs.append(proc.wait())
        if completed:
            # Fail closed: a failed download/decompress must never look like a
            # replay hour with no matching events. grep exit 1 is "no match".
            if grep_rc not in (0, 1):
                raise RuntimeError(f"replay grep failed with exit {grep_rc}")
            for command, rc in zip(commands, proc_rcs):
                if rc != 0:
                    raise RuntimeError(
                        "replay pipeline command failed "
                        f"({command[0]} exit {rc}): {' '.join(command)}"
                    )
    finally:
        pattern_file.close()
        try:
            Path(pattern_file.name).unlink()
        except OSError:
            pass


def _stream_source_lines(
    path: Path | None,
    *,
    url: str | None,
    patterns: dict[str, bytes],
) -> Iterable[bytes]:
    pattern_values = list(patterns.values())
    if not pattern_values:
        return
    if path is not None and path.suffix in (".zst", ".zstd"):
        if shutil.which("zstd") and shutil.which("grep"):
            yield from _pipeline_lines([["zstd", "-dc", str(path)]], pattern_values)
            return
    if path is not None:
        # Plain JSONL, or zstd CLI unavailable: filter in Python.
        if path.suffix in (".zst", ".zstd"):
            if zstandard is None:
                raise RuntimeError("zstandard is required for .zst replay files")
            with path.open("rb") as handle:
                reader = zstandard.ZstdDecompressor().stream_reader(handle)
                for line in reader:
                    if any(p in line for p in pattern_values):
                        yield line
            return
        with path.open("rb") as handle:
            for line in handle:
                if any(p in line for p in pattern_values):
                    yield line
        return
    if url is not None:
        if shutil.which("curl") and shutil.which("zstd") and shutil.which("grep"):
            yield from _pipeline_lines(
                [["curl", "-fsSL", url], ["zstd", "-dc"]], pattern_values
            )
            return
        raise RuntimeError("curl, zstd and grep are required for URL replay mode")
    raise ValueError("no replay source")


def _ingest_lines(
    lines: Iterable[bytes],
    contexts: Sequence[dict[str, Any]],
    by_mint: dict[str, list[int]],
    seq_start: int,
) -> int:
    seq = seq_start
    for raw_line in lines:
        event = _event_from_line(raw_line)
        if event is None:
            continue
        mint = event.get("mint")
        if not isinstance(mint, str):
            continue
        indices = by_mint.get(mint)
        if not indices:
            continue
        ts = _to_int(event.get("timestamp"))
        action = event.get("action")
        raw_pool = event.get("poolId")
        pool_id = str(raw_pool).strip() if raw_pool is not None else ""
        px = _to_float(event.get("priceSol"))
        for index in indices:
            _ingest_event(
                contexts[index],
                action=action if isinstance(action, str) else None,
                ts=ts,
                px=px,
                pool_id=pool_id,
                seq=seq,
            )
        seq += 1
    return seq


def _close_price(
    prints: Sequence[dict[str, Any]],
    deadline_ms: int,
    *,
    freshness_ms: float,
) -> tuple[float | None, int | None]:
    best: dict[str, Any] | None = None
    for item in prints:
        if item["ts"] > deadline_ms:
            continue
        if best is None or (item["ts"], item["seq"]) >= (
            best["ts"],
            best["seq"],
        ):
            best = item
    if best is None:
        return None, None
    if deadline_ms - best["ts"] > freshness_ms:
        return None, best["ts"]
    return float(best["px"]), best["ts"]


def _finalize_contexts(
    contexts: Sequence[dict[str, Any]],
    *,
    fee: float,
    freshness_ms: float,
    notional_sol: float,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    details: list[dict[str, Any]] = []
    status_counts: Counter[str] = Counter()
    for context in contexts:
        row = context["trade"]
        recorded_exit = _to_float(row.get("exit_px"))
        recorded_pnl = _to_float(row.get("pnl_sol"))
        if not context["migration_found"]:
            status = "missing_migration_event"
            pool_id = ""
        elif not context["migration_pool_id"]:
            status = "missing_migration_pool_id"
            pool_id = ""
        else:
            pool_id = context["migration_pool_id"]
            status = ""

        prints = sorted(
            context["prints"], key=lambda item: (item["ts"], item["seq"])
        )
        entry_ts = context["entry_ts"]
        entry_px = context["entry_px"]
        exit_ts = context["exit_ts"]
        entry_print: dict[str, Any] | None = None
        if pool_id:
            candidates = [
                item
                for item in prints
                if item["ts"] == entry_ts
                and abs(item["px"] - entry_px)
                <= max(abs(entry_px), 1e-18) * 1e-9
            ]
            if candidates:
                entry_print = candidates[0]
        if not status:
            if entry_print is None:
                status = "missing_entry_print"
            elif not entry_print["pool_id"]:
                status = "unknown_entry_print"
            elif entry_print["pool_id"] != pool_id:
                status = "foreign_entry_print"
            else:
                status = "pool_locked"

        # Unfiltered replay mark for validation against the recorded row.
        all_from_entry = [
            item for item in prints if item["ts"] >= entry_ts
        ]
        validation_exit, _ = _close_price(
            all_from_entry, exit_ts, freshness_ms=freshness_ms
        )
        if recorded_exit is None and validation_exit is None:
            validation_matches = True
        elif recorded_exit is None or validation_exit is None:
            validation_matches = False
        else:
            validation_matches = abs(validation_exit - recorded_exit) <= max(
                abs(recorded_exit), 1e-18
            ) * 1e-9

        locked_exit: float | None = None
        locked_ret: float | None = None
        locked_pnl: float | None = None
        locked_prints_n = 0
        foreign_prints = 0
        unknown_prints = 0
        if status == "pool_locked" and entry_print is not None:
            entry_position = prints.index(entry_print)
            after_entry = prints[entry_position:]
            locked_prints = [
                item
                for item in after_entry
                if item["pool_id"] == pool_id and item["ts"] <= exit_ts
            ]
            locked_prints_n = len(locked_prints)
            for item in after_entry:
                if item is entry_print:
                    continue
                if item["ts"] > exit_ts:
                    break
                if not item["pool_id"]:
                    unknown_prints += 1
                elif item["pool_id"] != pool_id:
                    foreign_prints += 1
            # Entry is always included in locked_prints when pool-locked.
            locked_exit, _ = _close_price(
                locked_prints, exit_ts, freshness_ms=freshness_ms
            )
            locked_ret, locked_pnl = trade_return(
                entry_px,
                locked_exit,
                fee=fee,
                notional_sol=notional_sol,
            )
        elif entry_print is not None:
            # Count foreign/unknown prints for non-locked rows too, so the
            # provenance diagnostics are complete.
            entry_position = prints.index(entry_print)
            for item in prints[entry_position + 1 :]:
                if item["ts"] > exit_ts:
                    break
                if not item["pool_id"]:
                    unknown_prints += 1
                elif pool_id and item["pool_id"] != pool_id:
                    foreign_prints += 1
        status_counts[status] += 1
        detail = {
            "mint": context["mint"],
            "trigger_ts": context["trigger_ts"],
            "entry_ts": entry_ts,
            "exit_ts": exit_ts,
            "migration_pool_id": pool_id or None,
            "entry_pool_id": (
                entry_print.get("pool_id") if entry_print is not None else None
            )
            or None,
            "status": status,
            "pool_locked": status == "pool_locked",
            "locked_exit_px": locked_exit,
            "locked_return_pct": locked_ret,
            "locked_pnl_sol": locked_pnl,
            "locked_prints_n": locked_prints_n,
            "foreign_prints": foreign_prints,
            "unknown_prints": unknown_prints,
            "validation_exit_px": validation_exit,
            "validation_matches_recorded_exit": validation_matches,
            "recorded_exit_px": recorded_exit,
            "recorded_pnl_sol": recorded_pnl,
        }
        details.append(detail)

    locked = [d for d in details if d["pool_locked"]]
    locked_pnls = [float(d["locked_pnl_sol"]) for d in locked]
    locked_rets = [float(d["locked_return_pct"]) for d in locked]
    recorded_locked_pnls = [
        float(d["recorded_pnl_sol"])
        for d in locked
        if d["recorded_pnl_sol"] is not None
    ]
    gains = sum(x for x in locked_pnls if x > 0)
    losses = -sum(x for x in locked_pnls if x < 0)
    summary: dict[str, Any] = {
        "trades": len(details),
        "status_counts": dict(sorted(status_counts.items())),
        "validation_mismatches": sum(
            1
            for d in details
            if not d["validation_matches_recorded_exit"]
        ),
        "pool_locked": {
            "n": len(locked),
            "pnl_sol": sum(locked_pnls) if locked_pnls else 0.0,
            "profit_factor": (gains / losses) if losses else None,
            "win_rate": (
                sum(1 for x in locked_pnls if x > 0) / len(locked_pnls)
                if locked_pnls
                else None
            ),
            "median_return": (
                sorted(locked_rets)[len(locked_rets) // 2]
                if locked_rets
                else None
            ),
            "recorded_pnl_sol_same_subset": (
                sum(recorded_locked_pnls) if recorded_locked_pnls else 0.0
            ),
            "foreign_prints": sum(d["foreign_prints"] for d in locked),
            "unknown_prints": sum(d["unknown_prints"] for d in locked),
            "locked_prints": sum(d["locked_prints_n"] for d in locked),
        },
    }
    return details, summary


def remark_from_files(
    trades: Sequence[dict[str, Any]],
    files: Sequence[Path],
    *,
    fee: float = 0.0125,
    freshness_ms: float = 60_000.0,
    notional_sol: float = 0.2,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    contexts = _make_contexts(trades)
    by_mint: dict[str, list[int]] = defaultdict(list)
    for index, context in enumerate(contexts):
        if context["mint"]:
            by_mint[context["mint"]].append(index)
    seq = 0
    for path in sorted(files, key=lambda p: (str(p.parent), str(p.name))):
        hour = _parse_file_hour(path)
        if hour is not None:
            indices = _contexts_for_hour(contexts, hour)
        else:
            indices = list(range(len(contexts)))
        patterns = _patterns_for_contexts(contexts, indices)
        if not patterns:
            continue
        seq = _ingest_lines(
            _stream_source_lines(path, url=None, patterns=patterns),
            contexts,
            by_mint,
            seq,
        )
    return _finalize_contexts(
        contexts,
        fee=fee,
        freshness_ms=freshness_ms,
        notional_sol=notional_sol,
    )


def remark_from_hours(
    trades: Sequence[dict[str, Any]],
    *,
    hours: Sequence[int],
    base_url: str,
    fee: float = 0.0125,
    freshness_ms: float = 60_000.0,
    notional_sol: float = 0.2,
    local_files: dict[int, Path] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    contexts = _make_contexts(trades)
    by_mint: dict[str, list[int]] = defaultdict(list)
    for index, context in enumerate(contexts):
        if context["mint"]:
            by_mint[context["mint"]].append(index)
    seq = 0
    for hour in sorted(set(hours)):
        indices = _contexts_for_hour(contexts, hour)
        patterns = _patterns_for_contexts(contexts, indices)
        if not patterns:
            continue
        if local_files and hour in local_files:
            source_path = local_files[hour]
            url = None
        else:
            dt = datetime.fromtimestamp(hour * 3600, tz=timezone.utc)
            url = f"{base_url.rstrip('/')}/{dt:%Y/%m/%d/%H}.jsonl.zst"
            source_path = None
        seq = _ingest_lines(
            _stream_source_lines(source_path, url=url, patterns=patterns),
            contexts,
            by_mint,
            seq,
        )
    return _finalize_contexts(
        contexts,
        fee=fee,
        freshness_ms=freshness_ms,
        notional_sol=notional_sol,
    )


def required_hours(trades: Sequence[dict[str, Any]]) -> list[int]:
    hours: set[int] = set()
    for row in trades:
        start = _hour_of(int(row["trigger_ts"]))
        end = _hour_of(int(row["exit_ts"]))
        for hour in range(start, end + 1):
            hours.add(hour)
    return sorted(hours)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path)
    parser.add_argument("--trades", type=Path)
    parser.add_argument("--files", nargs="*", type=Path, default=None)
    parser.add_argument(
        "--fetch",
        action="store_true",
        help="stream missing required hours from replay.pumpapi.io",
    )
    parser.add_argument(
        "--base-url", default="https://replay.pumpapi.io"
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        help="when --fetch is set, use existing *.jsonl.zst files here by hour",
    )
    parser.add_argument("--jsonl", type=Path, help="write per-trade detail rows")
    parser.add_argument("--json", action="store_true", help="print JSON summary")
    parser.add_argument("--fee", type=float, default=None)
    parser.add_argument("--freshness-ms", type=float, default=None)
    parser.add_argument("--notional-sol", type=float, default=None)
    args = parser.parse_args(argv)

    trades_path = args.trades
    if trades_path is None:
        if args.run_dir is None:
            parser.error("either --run-dir or --trades is required")
        trades_path = args.run_dir / "trades.jsonl"
    if not trades_path.is_file():
        parser.error(f"trades file not found: {trades_path}")
    trades = load_trades(trades_path)
    if not trades:
        print("no trades found", file=sys.stderr)
        return 1
    params = _run_parameters(args.run_dir, default_notional=0.2)
    fee = params["fee"] if args.fee is None else args.fee
    freshness_ms = (
        params["freshness_ms"] if args.freshness_ms is None else args.freshness_ms
    )
    notional = (
        params["notional_sol"] if args.notional_sol is None else args.notional_sol
    )

    if args.fetch:
        hours = required_hours(trades)
        local_files: dict[int, Path] = {}
        if args.cache_dir and args.cache_dir.is_dir():
            for path in args.cache_dir.glob("*.jsonl.zst"):
                hour = _parse_file_hour(path)
                if hour is not None:
                    local_files[hour] = path
        details, summary = remark_from_hours(
            trades,
            hours=hours,
            base_url=args.base_url,
            fee=fee,
            freshness_ms=freshness_ms,
            notional_sol=notional,
            local_files=local_files,
        )
        summary["hours"] = len(hours)
    else:
        files = list(args.files or [])
        if not files and args.run_dir is not None:
            # Default: every replay file already present beside a downloaded
            # run export is not assumed; require explicit --files.
            parser.error("--files is required without --fetch")
        details, summary = remark_from_files(
            trades,
            files,
            fee=fee,
            freshness_ms=freshness_ms,
            notional_sol=notional,
        )

    if args.jsonl is not None:
        args.jsonl.parent.mkdir(parents=True, exist_ok=True)
        with args.jsonl.open("w", encoding="utf-8") as handle:
            for detail in details:
                handle.write(json.dumps(detail, separators=(",", ":")) + "\n")
    if args.json:
        print(json.dumps(summary, indent=2, sort_keys=True))
    else:
        print(f"trades {summary['trades']}")
        print("statuses " + " ".join(
            f"{k}={v}" for k, v in summary["status_counts"].items()
        ))
        print(
            "validation_mismatches "
            f"{summary['validation_mismatches']}"
        )
        locked = summary["pool_locked"]
        print(
            "pool_locked "
            f"n={locked['n']} pnl={locked['pnl_sol']:+.4f} "
            f"PF={locked['profit_factor']} "
            f"recorded_same_subset={locked['recorded_pnl_sol_same_subset']:+.4f} "
            f"foreign_prints={locked['foreign_prints']} "
            f"unknown_prints={locked['unknown_prints']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
