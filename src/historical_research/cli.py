"""CLI for the isolated read-only historical replay/delay optimizer."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Sequence

from .config import (
    ENTRY_DELAYS_MS,
    EXIT_DELAYS_MS,
    HOLDING_PERIODS_MS,
    REPLAY_BASE_URL,
    BundleConfig,
    FrozenStrategyConfig,
    LatencyConfig,
    ResearchConfig,
    SplitsConfig,
)
from .fetch import FetchError, download_hour
from .ingest import CorpusIngestError, list_expected_hours
from .pipeline import rebuild_research_reports, run_research


def _parse_days(values: Sequence[str]) -> tuple[str, ...]:
    days: list[str] = []
    for value in values:
        for item in str(value).split(","):
            day = item.strip()
            if not day:
                continue
            try:
                datetime.strptime(day, "%Y-%m-%d")
            except ValueError as exc:
                raise SystemExit(f"invalid --days value {day!r}; expected YYYY-MM-DD") from exc
            if day not in days:
                days.append(day)
    if not days:
        raise SystemExit("at least one --days value is required")
    return tuple(sorted(days))


def _parse_hours(value: str) -> tuple[int, ...]:
    text = str(value).strip().lower()
    if text in ("all", "*"):
        return tuple(range(24))
    hours: set[int] = set()
    for token in text.split(","):
        token = token.strip()
        if not token:
            continue
        if "-" in token:
            start_text, end_text = token.split("-", 1)
            start, end = int(start_text), int(end_text)
            for hour in range(start, end + 1):
                hours.add(hour)
        else:
            hours.add(int(token))
    if not hours:
        raise SystemExit("--hours cannot be empty")
    for hour in hours:
        if hour < 0 or hour > 23:
            raise SystemExit(f"--hours value out of range: {hour}")
    return tuple(sorted(hours))


def _parse_int_list(value: str | None, default: Sequence[int], *, name: str) -> tuple[int, ...]:
    if value is None:
        return tuple(int(item) for item in default)
    result: list[int] = []
    for token in str(value).split(","):
        token = token.strip()
        if not token:
            continue
        try:
            number = int(token)
        except ValueError as exc:
            raise SystemExit(f"invalid {name} integer: {token!r}") from exc
        if number < 0:
            raise SystemExit(f"{name} values must be non-negative")
        if number not in result:
            result.append(number)
    if not result:
        raise SystemExit(f"{name} cannot be empty")
    return tuple(result)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="historical_research",
        description=(
            "Read-only PumpAPI historical replay, direct-pool execution simulation "
            "and delay optimization research. Never touches paper/live state."
        ),
    )
    parser.add_argument(
        "--days",
        nargs="+",
        default=["2026-11-22"],
        help="UTC replay day(s) YYYY-MM-DD (space or comma separated)",
    )
    parser.add_argument(
        "--hours",
        default="all",
        help="hour selection: all, 0-23, 0,1,..., or ranges like 14-23",
    )
    parser.add_argument(
        "--replay-root",
        type=Path,
        default=Path("/mnt/HDD/PumpAPI_Replay_Zst"),
        help="local replay archive root (YYYY/MM/DD/HH.jsonl.zst)",
    )
    parser.add_argument(
        "--output-root",
        type=Path,
        default=Path("output/historical_optimizer"),
        help="root directory for isolated research run outputs",
    )
    parser.add_argument("--run-name", default=None, help="optional run subdirectory name")
    parser.add_argument("--run-dir", type=Path, default=None, help="explicit run directory")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--strict-json-scan", action="store_true")
    parser.add_argument("--allow-missing-hours", action="store_true")
    parser.add_argument("--allow-corrupt-hours", action="store_true")
    parser.add_argument("--no-checksum", action="store_true")
    parser.add_argument("--no-reuse-cache", action="store_true")
    parser.add_argument(
        "--fetch-missing",
        action="store_true",
        help="download missing selected hours from replay.pumpapi.io (read-only)",
    )
    parser.add_argument("--remote-base-url", default=REPLAY_BASE_URL)
    parser.add_argument("--remote-retries", type=int, default=4)
    parser.add_argument("--remote-timeout-s", type=float, default=60.0)
    parser.add_argument("--max-state-age-ms", type=int, default=60_000)

    grid = parser.add_argument_group("sweep grids")
    grid.add_argument(
        "--entry-delays-ms",
        default=",".join(str(v) for v in ENTRY_DELAYS_MS),
    )
    grid.add_argument(
        "--exit-delays-ms",
        default=",".join(str(v) for v in EXIT_DELAYS_MS),
    )
    grid.add_argument(
        "--holding-periods-ms",
        default=",".join(str(v) for v in HOLDING_PERIODS_MS),
    )

    latency = parser.add_argument_group("modeled latency components (ms, not doubled)")
    latency.add_argument("--entry-feed-latency-ms", type=int, default=0)
    latency.add_argument("--entry-execution-latency-ms", type=int, default=0)
    latency.add_argument("--exit-feed-latency-ms", type=int, default=0)
    latency.add_argument("--exit-execution-latency-ms", type=int, default=0)

    bundles = parser.add_argument_group("suspected bundle heuristic")
    bundles.add_argument("--bundle-window-ms", type=int, default=3)
    bundles.add_argument("--bundle-max-span-ms", type=int, default=50)
    bundles.add_argument("--bundle-min-transactions", type=int, default=2)
    bundles.add_argument("--bundle-no-same-block", action="store_true")
    bundles.add_argument("--no-bundle", action="store_true")

    splits = parser.add_argument_group("chronological splits")
    splits.add_argument("--train-fraction", type=float, default=0.6)
    splits.add_argument("--validation-fraction", type=float, default=0.2)
    splits.add_argument("--min-selection-trades", type=int, default=20)
    splits.add_argument(
        "--min-entry-coverage",
        type=float,
        default=0.95,
        help=(
            "minimum fraction of baseline validation entries a candidate must "
            "also enter to be eligible for selection"
        ),
    )
    splits.add_argument(
        "--min-exit-coverage",
        type=float,
        default=0.95,
        help=(
            "minimum fraction of a candidate's filled validation entries that "
            "must have a filled exit to be eligible for selection"
        ),
    )
    splits.add_argument("--bootstrap-resamples", type=int, default=500)
    splits.add_argument("--bootstrap-seed", type=int, default=20261226)
    splits.add_argument(
        "--block-bootstrap-block-size",
        type=int,
        default=5,
        help="chronological trade block size for moving-block bootstrap CIs",
    )
    splits.add_argument(
        "--adverse-case-limit", type=int, default=100
    )

    parser.add_argument(
        "--rebuild-report-only",
        action="store_true",
        help=(
            "recompute metrics/common-subset/bootstrap/report artifacts from an "
            "existing run's trades.jsonl without re-ingesting or re-simulating"
        ),
    )

    strategy = parser.add_argument_group("frozen strategy baseline (defaults frozen)")
    strategy.add_argument("--notional-sol", type=float, default=0.2)
    strategy.add_argument("--starting-sol", type=float, default=10.0)
    strategy.add_argument("--max-first-print-sol", type=float, default=10.0)
    strategy.add_argument("--fee", type=float, default=0.0125)

    parser.add_argument("--json", action="store_true", help="print machine-readable result")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    days = _parse_days(args.days)
    hours = _parse_hours(args.hours)
    if args.workers < 1:
        raise SystemExit("--workers must be >= 1")
    if args.block_bootstrap_block_size < 1:
        raise SystemExit("--block-bootstrap-block-size must be >= 1")
    if args.rebuild_report_only:
        if not args.run_dir:
            raise SystemExit("--rebuild-report-only requires --run-dir")
        try:
            result = rebuild_research_reports(Path(args.run_dir))
        except (OSError, ValueError, KeyError) as exc:
            print(f"historical research report rebuild failed: {exc}", file=sys.stderr)
            return 1
        if args.json:
            print(
                json.dumps(
                    {
                        "run_dir": result["run_dir"],
                        "parity_passed": result["parity_passed"],
                        "scenario_count": len(result["scenario_order"]),
                        "final_selected": result["optimization"].get(
                            "final_selected"
                        ),
                    },
                    indent=2,
                    sort_keys=True,
                )
            )
        else:
            print(f"run_dir: {result['run_dir']}")
            print(f"scenarios_rebuilt: {len(result['scenario_order'])}")
        return 0 if result["parity_passed"] else 2
    if args.max_state_age_ms < 0:
        max_state_age_ms: int | None = None
    else:
        max_state_age_ms = int(args.max_state_age_ms)

    strategy = replace(
        FrozenStrategyConfig(),
        notional_sol=float(args.notional_sol),
        starting_sol=float(args.starting_sol),
        max_first_print_sol=float(args.max_first_print_sol),
        fee=float(args.fee),
    )
    latency = LatencyConfig(
        entry_feed_latency_ms=int(args.entry_feed_latency_ms),
        entry_execution_latency_ms=int(args.entry_execution_latency_ms),
        exit_feed_latency_ms=int(args.exit_feed_latency_ms),
        exit_execution_latency_ms=int(args.exit_execution_latency_ms),
    )
    bundle = BundleConfig(
        enabled=not bool(args.no_bundle),
        window_ms=int(args.bundle_window_ms),
        min_transactions=int(args.bundle_min_transactions),
        max_span_ms=int(args.bundle_max_span_ms),
        require_same_block=not bool(args.bundle_no_same_block),
    )
    splits = SplitsConfig(
        train_fraction=float(args.train_fraction),
        validation_fraction=float(args.validation_fraction),
        selection_split="validation",
        min_selection_trades=int(args.min_selection_trades),
        min_entry_coverage=float(args.min_entry_coverage),
        min_exit_coverage=float(args.min_exit_coverage),
    )
    config = ResearchConfig(
        replay_root=Path(args.replay_root),
        days=days,
        hours=hours,
        workers=int(args.workers),
        strict_json_scan=bool(args.strict_json_scan),
        allow_missing_hours=bool(args.allow_missing_hours or args.fetch_missing),
        allow_corrupt_hours=bool(args.allow_corrupt_hours),
        reuse_cache=not bool(args.no_reuse_cache),
        checksum_archives=not bool(args.no_checksum),
        strategy=strategy,
        latency=latency,
        bundle=bundle,
        splits=splits,
        entry_delays_ms=_parse_int_list(
            args.entry_delays_ms, ENTRY_DELAYS_MS, name="entry-delays-ms"
        ),
        exit_delays_ms=_parse_int_list(
            args.exit_delays_ms, EXIT_DELAYS_MS, name="exit-delays-ms"
        ),
        holding_periods_ms=_parse_int_list(
            args.holding_periods_ms, HOLDING_PERIODS_MS, name="holding-periods-ms"
        ),
        bootstrap_resamples=int(args.bootstrap_resamples),
        bootstrap_seed=int(args.bootstrap_seed),
        block_bootstrap_block_size=int(args.block_bootstrap_block_size),
        adverse_case_limit=int(args.adverse_case_limit),
        run_dir=Path(args.run_dir) if args.run_dir else None,
        max_state_age_ms=max_state_age_ms,
        remote_base_url=str(args.remote_base_url),
        remote_retries=int(args.remote_retries),
        remote_timeout_s=float(args.remote_timeout_s),
    )

    if args.fetch_missing:
        _present, missing = list_expected_hours(config.replay_root, days, hours)
        for item in missing:
            destination = config.replay_root / item.day / f"{item.hour:02d}.jsonl.zst"
            print(
                f"fetching missing replay hour {item.day}/{item.hour:02d} -> {destination}",
                file=sys.stderr,
            )
            try:
                download_hour(
                    item.day,
                    item.hour,
                    destination,
                    base_url=config.remote_base_url,
                    retries=config.remote_retries,
                    timeout_s=config.remote_timeout_s,
                )
            except FetchError as exc:
                print(f"fetch failed: {exc}", file=sys.stderr)
                return 3

    try:
        result = run_research(
            config,
            output_root=Path(args.output_root),
            run_name=args.run_name,
        )
    except (CorpusIngestError, FetchError) as exc:
        print(f"historical research failed: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(
            json.dumps(
                {
                    "run_dir": result["run_dir"],
                    "parity_passed": result["parity_passed"],
                    "elapsed_s": round(result["elapsed_s"], 3),
                    "scenario_count": len(result["scenario_order"]),
                    "final_selected": result["optimization"].get(
                        "final_selected"
                    ),
                },
                indent=2,
                sort_keys=True,
            )
        )
    else:
        print(f"run_dir: {result['run_dir']}")
        print(f"parity_passed: {result['parity_passed']}")
        print(f"scenarios: {len(result['scenario_order'])}")
        print(f"elapsed_s: {result['elapsed_s']:.1f}")
        final = result["optimization"].get("final_selected") or {}
        print(f"final_selected: {final.get('scenario')}")
    return 0 if result["parity_passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
