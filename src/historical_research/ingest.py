"""Read-only archive discovery, bounded streaming, filtering and manifests."""

from __future__ import annotations

import hashlib
import heapq
import io
import json
import os
import re
from collections import Counter, deque
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator

import zstandard

try:
    import orjson

    def _loads(raw: bytes | str) -> Any:
        return orjson.loads(raw)

    def _dumps(obj: Any) -> bytes:
        return orjson.dumps(obj)

except ImportError:  # pragma: no cover
    def _loads(raw: bytes | str) -> Any:
        return json.loads(raw)

    def _dumps(obj: Any) -> bytes:
        return json.dumps(obj, separators=(",", ":")).encode("utf-8")


from stream_migrate_lane import WSOL_MINT, is_liquidity_candidate, to_float

from .config import ResearchConfig
from .normalize import NormalizationStats, line_fingerprint, normalize_event

MINT_RE = re.compile(rb'"mint"\s*:\s*"([^"]+)"')
TIMESTAMP_RE = re.compile(rb'"timestamp"\s*:\s*(\d+)')
ACTION_RE = re.compile(rb'"action"\s*:\s*"([a-z]+)"')
RELEVANT_FILTER_ACTIONS = frozenset(
    {"migrate", "buy", "sell", "add", "remove", "create", "createPool"}
)


class CorpusIngestError(RuntimeError):
    """Fail-closed error for missing, corrupt or unreadable archive data."""


@dataclass(frozen=True, slots=True)
class ArchiveHour:
    day: str
    hour: int
    path: Path

    @property
    def hour_label(self) -> str:
        return f"{self.hour:02d}"

    @property
    def relative_name(self) -> str:
        return f"{self.day}/{self.hour:02d}.jsonl.zst"


def sha256_file(path: Path, *, chunk_size: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def list_expected_hours(
    replay_root: Path,
    days: Iterable[str],
    hours: Iterable[int] = range(24),
) -> tuple[list[ArchiveHour], list[dict[str, Any]]]:
    present: list[ArchiveHour] = []
    missing: list[dict[str, Any]] = []
    hour_list = sorted({int(h) for h in hours})
    for day in days:
        for hour in hour_list:
            path = replay_root / day / f"{hour:02d}.jsonl.zst"
            if path.is_file() and path.stat().st_size > 0:
                present.append(ArchiveHour(day=day, hour=hour, path=path))
            else:
                missing.append(
                    {
                        "day": day,
                        "hour": hour,
                        "expected_path": str(path),
                        "reason": "missing_or_zero_size",
                    }
                )
    return present, missing


def _shape_valid_json_line(stripped: bytes) -> bool:
    return stripped.startswith(b"{") and stripped.endswith(b"}")


class _HashingReader:
    """File-like tee that hashes compressed bytes as Zstandard reads them."""

    def __init__(self, raw: Any, digest: Any) -> None:
        self._raw = raw
        self._digest = digest

    def read(self, size: int = -1) -> bytes:
        chunk = self._raw.read(size)
        if chunk:
            self._digest.update(chunk)
        return chunk

    def readinto(self, buffer: Any) -> int:
        count = self._raw.readinto(buffer)
        if count:
            self._digest.update(memoryview(buffer)[:count])
        return count

    def readable(self) -> bool:
        return True

    def writable(self) -> bool:
        return False

    def seekable(self) -> bool:
        return False

    def flush(self) -> None:
        return None

    def close(self) -> None:
        self._raw.close()

    @property
    def closed(self) -> bool:
        return self._raw.closed


def _read_zst_lines(path: Path, digest: Any | None = None) -> Iterator[bytes]:
    with path.open("rb") as raw:
        source: Any = raw if digest is None else _HashingReader(raw, digest)
        reader = zstandard.ZstdDecompressor().stream_reader(
            source,
            read_across_frames=True,
        )
        buffered = io.BufferedReader(reader, buffer_size=1 << 20)
        yield from buffered


def _read_plain_lines(path: Path, digest: Any | None = None) -> Iterator[bytes]:
    with path.open("rb") as raw:
        for line in raw:
            if digest is not None:
                digest.update(line)
            yield line


def iter_archive_lines(
    path: Path, *, digest: Any | None = None
) -> Iterator[bytes]:
    if path.name.endswith(".zst"):
        yield from _read_zst_lines(path, digest)
    else:
        yield from _read_plain_lines(path, digest)


def extract_mint_bytes(line: bytes) -> bytes | None:
    match = MINT_RE.search(line)
    return match.group(1) if match else None


def extract_timestamp_line(line: bytes) -> int | None:
    match = TIMESTAMP_RE.search(line)
    if match is None:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def scan_migrations_worker(args: tuple[str, bool, bool]) -> dict[str, Any]:
    """Scan one hourly archive for migrations and structural health counters."""
    path_text, strict_json, checksum = args
    path = Path(path_text)
    stats: Counter[str] = Counter()
    migrations: list[dict[str, Any]] = []
    read_error: str | None = None
    line_no = 0
    last_parsed_ts: int | None = None
    digest = hashlib.sha256() if checksum else None
    try:
        for raw_line in iter_archive_lines(path, digest=digest):
            line_no += 1
            stats["lines_total"] += 1
            stripped = raw_line.strip()
            if not stripped:
                stats["empty_lines"] += 1
                continue
            if not _shape_valid_json_line(stripped):
                stats["shape_malformed_lines"] += 1
                continue
            should_parse = strict_json
            if not should_parse and b"migrate" in stripped and b'"action"' in stripped:
                should_parse = True
            if not should_parse:
                continue
            try:
                event = _loads(stripped)
            except Exception:
                stats["malformed_json_lines"] += 1
                continue
            if not isinstance(event, dict):
                stats["non_object_json_lines"] += 1
                continue
            action = event.get("action")
            if action == "migrate":
                migrations.append(
                    {
                        "source_file": str(path),
                        "source_line": line_no,
                        "event": event,
                    }
                )
                ts = event.get("timestamp")
                if isinstance(ts, int):
                    if last_parsed_ts is not None and ts < last_parsed_ts:
                        stats["out_of_order_migration_lines"] += 1
                    last_parsed_ts = ts
    except Exception as exc:  # zstd, IO or decode failure
        read_error = f"{type(exc).__name__}: {exc}"
        stats["read_error"] = 1

    size = path.stat().st_size if path.exists() else 0
    return {
        "path": str(path),
        "size": size,
        "sha256": digest.hexdigest() if digest is not None else None,
        "migrations": migrations,
        "stats": dict(stats),
        "read_error": read_error,
        "line_count": line_no,
    }


def filter_hour_worker(args: tuple[Any, ...]) -> dict[str, Any]:
    """Filter one hourly archive to candidate-mint windows, preserving raw lines."""
    (
        path_text,
        cache_path_text,
        interval_items,
        relevant_actions,
        strict_json,
    ) = args
    path = Path(path_text)
    cache_path = Path(cache_path_text)
    intervals: dict[bytes, list[tuple[int, int]]] = {
        bytes(mint): [tuple(span) for span in spans]
        for mint, spans in interval_items
    }
    actions = set(relevant_actions)
    stats: Counter[str] = Counter()
    read_error: str | None = None
    kept: list[tuple[int, int, bytes]] = []
    source_seq = 0
    last_source_ts: int | None = None
    try:
        for raw_line in iter_archive_lines(path):
            source_seq += 1
            stats["lines_total"] += 1
            stripped = raw_line.strip()
            if not stripped:
                stats["empty_lines"] += 1
                continue
            if not _shape_valid_json_line(stripped):
                stats["shape_malformed_lines"] += 1
                continue
            if strict_json:
                try:
                    parsed = _loads(stripped)
                except Exception:
                    stats["malformed_json_lines"] += 1
                    continue
                if not isinstance(parsed, dict):
                    stats["non_object_json_lines"] += 1
                    continue
                mint = parsed.get("mint")
                mint_bytes = str(mint).encode("utf-8") if mint else None
                ts = parsed.get("timestamp")
                action = parsed.get("action")
                action_text = str(action or "")
            else:
                if b'"mint"' not in stripped:
                    continue
                mint_bytes = extract_mint_bytes(stripped)
                if mint_bytes is None or mint_bytes not in intervals:
                    stats["non_candidate_lines_skipped"] += 1
                    continue
                ts = extract_timestamp_line(stripped)
                action_text = None
                parsed = None
            if mint_bytes is None or mint_bytes not in intervals:
                continue
            if not isinstance(ts, int):
                stats["candidate_missing_timestamp"] += 1
                continue
            if last_source_ts is not None and ts < last_source_ts:
                stats["out_of_order_kept_lines"] += 1
            last_source_ts = ts
            if not any(start <= ts <= end for start, end in intervals[mint_bytes]):
                stats["candidate_outside_window_skipped"] += 1
                continue
            if parsed is None:
                try:
                    parsed = _loads(stripped)
                except Exception:
                    stats["malformed_json_lines"] += 1
                    continue
                if not isinstance(parsed, dict):
                    stats["non_object_json_lines"] += 1
                    continue
                action_text = str(parsed.get("action") or "")
                parsed_ts = parsed.get("timestamp")
                if isinstance(parsed_ts, int) and parsed_ts != ts:
                    ts = parsed_ts
                    if not any(
                        start <= ts <= end for start, end in intervals[mint_bytes]
                    ):
                        stats["candidate_outside_window_skipped"] += 1
                        continue
            if action_text not in actions:
                stats["candidate_action_skipped"] += 1
                continue
            stats["kept_lines"] += 1
            # Keep the original raw JSON line (without readline newline), preserve
            # all original fields; newline is restored on write.
            kept.append((ts, source_seq, stripped))
    except Exception as exc:
        read_error = f"{type(exc).__name__}: {exc}"
        stats["read_error"] = 1

    kept.sort(key=lambda item: (item[0], item[1]))
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = cache_path.with_name(cache_path.name + ".part")
    digest = hashlib.sha256()
    try:
        with temp_path.open("wb") as raw_out:
            compressor = zstandard.ZstdCompressor(level=3)
            with compressor.stream_writer(raw_out, closefd=False) as writer:
                previous_ts: int | None = None
                for ts, _seq, line in kept:
                    if previous_ts is not None and ts < previous_ts:
                        stats["cache_order_violations"] += 1
                    previous_ts = ts
                    payload = line + b"\n"
                    digest.update(payload)
                    writer.write(payload)
            raw_out.flush()
            os.fsync(raw_out.fileno())
        os.replace(temp_path, cache_path)
    except Exception:
        if temp_path.exists():
            temp_path.unlink()
        raise
    cache_size = cache_path.stat().st_size if cache_path.exists() else 0
    return {
        "source_path": str(path),
        "cache_path": str(cache_path),
        "stats": dict(stats),
        "read_error": read_error,
        "kept_lines": len(kept),
        "first_ts": kept[0][0] if kept else None,
        "last_ts": kept[-1][0] if kept else None,
        "cache_size": cache_size,
        "uncompressed_sha256": digest.hexdigest(),
        "cache_sha256": sha256_file(cache_path) if cache_path.exists() else None,
    }


def _map_workers(
    function: Any,
    jobs: list[tuple[Any, ...]],
    workers: int,
) -> list[dict[str, Any]]:
    if not jobs:
        return []
    if workers <= 1 or len(jobs) == 1:
        return [function(job) for job in jobs]
    with ProcessPoolExecutor(max_workers=min(workers, len(jobs))) as pool:
        return list(pool.map(function, jobs))


def qualifying_candidates(
    migration_records: list[dict[str, Any]],
    config: ResearchConfig,
) -> list[dict[str, Any]]:
    """Migration-level gate used for the pass-2 candidate mint universe."""
    strategy = config.strategy
    candidates: list[dict[str, Any]] = []
    for record in migration_records:
        event = record.get("event") if "event" in record else record
        if not isinstance(event, dict) or event.get("action") != "migrate":
            continue
        mint = event.get("mint")
        pool = str(event.get("pool") or "")
        pool_id = str(event.get("poolId") or "").strip()
        quote_mint = event.get("quoteMint")
        liquidity = to_float(event.get("quoteInPool"))
        if not mint:
            continue
        if quote_mint != strategy.quote_mint:
            continue
        if not is_liquidity_candidate(
            liquidity,
            pool,
            min_liquidity_sol=strategy.min_liquidity_sol,
            allowed_pools=strategy.allowed_pools,
            quote_mint=quote_mint,
        ):
            continue
        if not pool_id:
            continue
        ts = event.get("timestamp")
        if not isinstance(ts, int):
            continue
        candidates.append(
            {
                "mint": str(mint),
                "trigger_ts": ts,
                "pool": pool,
                "pool_id": pool_id,
                "liquidity_sol": float(liquidity or 0.0),
                "raw_event": event,
                "source_file": record.get("source_file"),
                "source_line": record.get("source_line"),
            }
        )
    candidates.sort(key=lambda row: (row["trigger_ts"], row["mint"]))
    return candidates


def candidate_interval_items(
    candidates: list[dict[str, Any]],
    config: ResearchConfig,
) -> list[tuple[bytes, list[tuple[int, int]]]]:
    window = config.collection_window_ms()
    merged: dict[bytes, list[tuple[int, int]]] = {}
    for candidate in candidates:
        mint_bytes = candidate["mint"].encode("utf-8")
        start = int(candidate["trigger_ts"])
        end = start + window
        merged.setdefault(mint_bytes, []).append((start, end))
    items: list[tuple[bytes, list[tuple[int, int]]]] = []
    for mint, spans in sorted(merged.items()):
        spans.sort()
        combined: list[tuple[int, int]] = []
        for start, end in spans:
            if combined and start <= combined[-1][1]:
                combined[-1] = (combined[-1][0], max(combined[-1][1], end))
            else:
                combined.append((start, end))
        items.append((mint, combined))
    return items


def _manifest_key(day: str, hour: int) -> str:
    return f"{day}/{hour:02d}"


def _filter_config_signature(
    config: ResearchConfig,
    interval_items: list[tuple[bytes, list[tuple[int, int]]]],
) -> str:
    payload = {
        "collection_window_ms": config.collection_window_ms(),
        "intervals": [
            (
                mint.decode("utf-8"),
                [[int(a), int(b)] for a, b in spans],
            )
            for mint, spans in interval_items
        ],
        "actions": sorted(RELEVANT_FILTER_ACTIONS),
        "strict": config.strict_json_scan,
        "filter_version": 1,
    }
    return hashlib.sha256(_dumps(payload)).hexdigest()


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def ingest_corpus(
    config: ResearchConfig,
    run_dir: Path,
) -> dict[str, Any]:
    """Build verified archive + filtered-cache manifests and filter events.

    All source archives are opened read-only. Raw candidate event lines are
    preserved unchanged inside compressed per-hour cache files.
    """
    present, missing = list_expected_hours(
        config.replay_root, config.days, config.hours
    )
    if missing and not config.allow_missing_hours:
        raise CorpusIngestError(
            f"{len(missing)} expected hourly archive(s) missing: {missing[:3]}"
        )
    scan_jobs = [
        (str(item.path), bool(config.strict_json_scan), bool(config.checksum_archives))
        for item in present
    ]
    scan_results = _map_workers(scan_migrations_worker, scan_jobs, config.workers)

    archive_entries: list[dict[str, Any]] = []
    migrations: list[dict[str, Any]] = []
    corruptions: list[dict[str, Any]] = []
    ingest_stats: Counter[str] = Counter()
    for item, result in zip(present, scan_results):
        entry = {
            "day": item.day,
            "hour": item.hour,
            "path": str(item.path),
            "relative_name": item.relative_name,
            "size": result["size"],
            "sha256": result["sha256"],
            "migrations": len(result["migrations"]),
            "stats": result["stats"],
            "read_error": result["read_error"],
        }
        archive_entries.append(entry)
        for key, value in result["stats"].items():
            ingest_stats[f"source.{key}"] += int(value)
        if result["read_error"]:
            corruptions.append(
                {
                    "day": item.day,
                    "hour": item.hour,
                    "path": str(item.path),
                    "error": result["read_error"],
                }
            )
        for raw in result["migrations"]:
            migrations.append(
                {
                    "day": item.day,
                    "hour": item.hour,
                    "source_file": raw["source_file"],
                    "source_line": raw["source_line"],
                    "event": raw["event"],
                }
            )

    archive_manifest = {
        "schema": "historical_research_archive_manifest_v1",
        "replay_root": str(config.replay_root),
        "days": list(config.days),
        "hours": list(config.hours),
        "files_present": len(present),
        "files_expected": len(present) + len(missing),
        "missing_hours": missing,
        "corrupt_hours": corruptions,
        "checksums_enabled": bool(config.checksum_archives),
        "files": archive_entries,
        "stats": dict(sorted(ingest_stats.items())),
    }
    _write_json(run_dir / "archive_manifest.json", archive_manifest)

    # Normalized migration records preserve the raw event for provenance.
    migration_records: list[dict[str, Any]] = []
    for sequence, item in enumerate(
        sorted(migrations, key=lambda row: (int(row["event"].get("timestamp") or 0), row["day"], row["hour"], row["source_line"]))
    ):
        normalized = normalize_event(
            item["event"],
            source_file=item["source_file"],
            source_line=item["source_line"],
            sequence=sequence,
            include_raw=False,
        )
        record = {
            "day": item["day"],
            "hour": item["hour"],
            "source_file": item["source_file"],
            "source_line": item["source_line"],
            "normalized": normalized,
            "event": item["event"],
        }
        migration_records.append(record)
    with (run_dir / "migrations.jsonl").open("w", encoding="utf-8") as handle:
        for record in migration_records:
            handle.write(json.dumps(record, separators=(",", ":"), sort_keys=True) + "\n")

    if corruptions and not config.allow_corrupt_hours:
        raise CorpusIngestError(
            f"{len(corruptions)} corrupt hourly archive(s): {corruptions[:3]}"
        )

    candidates = qualifying_candidates(migration_records, config)
    intervals = candidate_interval_items(candidates, config)
    signature = _filter_config_signature(config, intervals)
    _write_json(
        run_dir / "candidate_migrations.json",
        {
            "schema": "historical_research_candidates_v1",
            "qualification": {
                "min_liquidity_sol": config.strategy.min_liquidity_sol,
                "allowed_pools": sorted(config.strategy.allowed_pools),
                "quote_mint": config.strategy.quote_mint,
                "requires_pool_id": True,
            },
            "collection_window_ms": config.collection_window_ms(),
            "candidate_count": len(candidates),
            "candidates": candidates,
            "filter_signature": signature,
        },
    )

    filtered_manifest_path = run_dir / "filtered_cache_manifest.json"
    previous: dict[str, Any] = {}
    if filtered_manifest_path.exists():
        try:
            previous = json.loads(filtered_manifest_path.read_text(encoding="utf-8"))
        except Exception:
            previous = {}
    prev_entries = {
        entry.get("day_hour"): entry
        for entry in previous.get("files", [])
        if isinstance(entry, dict)
    }

    cache_files: list[Path] = []
    filtered_entries: list[dict[str, Any]] = []
    filter_jobs: list[tuple[Any, ...]] = []
    job_meta: list[dict[str, Any]] = []
    reused = 0

    for item, result in zip(present, scan_results):
        key = _manifest_key(item.day, item.hour)
        cache_path = run_dir / config.cache_dir_name / item.day / f"{item.hour:02d}.jsonl.zst"
        cache_files.append(cache_path)
        prev = prev_entries.get(key)
        can_reuse = False
        if (
            config.reuse_cache
            and prev is not None
            and cache_path.is_file()
            and prev.get("filter_signature") == signature
            and prev.get("source_sha256") == result.get("sha256")
            and prev.get("source_size") == result.get("size")
            and prev.get("cache_sha256")
        ):
            actual = sha256_file(cache_path)
            can_reuse = actual == prev.get("cache_sha256")
        if can_reuse:
            reused += 1
            filtered_entries.append(dict(prev, reused=True))
            continue
        filter_jobs.append(
            (
                str(item.path),
                str(cache_path),
                intervals,
                sorted(RELEVANT_FILTER_ACTIONS),
                bool(config.strict_json_scan),
            )
        )
        job_meta.append(
            {
                "day": item.day,
                "hour": item.hour,
                "day_hour": key,
                "source_path": str(item.path),
                "source_sha256": result.get("sha256"),
                "source_size": result.get("size"),
                "filter_signature": signature,
                "cache_path": str(cache_path),
            }
        )

    filter_results = _map_workers(filter_hour_worker, filter_jobs, config.workers)
    for meta, result in zip(job_meta, filter_results):
        for stat_key, value in result["stats"].items():
            ingest_stats[f"filter.{stat_key}"] += int(value)
        if result["read_error"]:
            corruptions.append(
                {
                    "day": meta["day"],
                    "hour": meta["hour"],
                    "path": meta["source_path"],
                    "error": result["read_error"],
                    "stage": "filter",
                }
            )
            if not config.allow_corrupt_hours:
                _write_json(
                    filtered_manifest_path,
                    {
                        "schema": "historical_research_filtered_cache_manifest_v1",
                        "filter_signature": signature,
                        "files": filtered_entries + previous.get("files", []),
                    },
                )
                raise CorpusIngestError(
                    f"corrupt archive while filtering: {meta['day']}/{meta['hour']:02d}: {result['read_error']}"
                )
        filtered_entries.append(
            {
                **meta,
                "cache_size": result["cache_size"],
                "cache_sha256": result["cache_sha256"],
                "uncompressed_sha256": result["uncompressed_sha256"],
                "kept_lines": result["kept_lines"],
                "first_ts": result["first_ts"],
                "last_ts": result["last_ts"],
                "stats": result["stats"],
                "reused": False,
            }
        )

    filtered_entries.sort(key=lambda row: row["day_hour"])
    filtered_manifest = {
        "schema": "historical_research_filtered_cache_manifest_v1",
        "filter_signature": signature,
        "filter_version": 1,
        "files_reused": reused,
        "files_filtered": len(filter_jobs),
        "files_present": len(present),
        "missing_hours": missing,
        "corrupt_hours": corruptions,
        "files": filtered_entries,
        "stats": dict(sorted(ingest_stats.items())),
        "preserves_raw_fields": True,
        "notes": (
            "Filtered cache files contain original raw PumpAPI JSON lines "
            "unchanged for candidate mints inside their collection windows, "
            "sorted by (timestamp, source line order)."
        ),
    }
    _write_json(filtered_manifest_path, filtered_manifest)

    _write_json(
        run_dir / "ingest_stats.json",
        {
            "schema": "historical_research_ingest_stats_v1",
            "stats": dict(sorted(ingest_stats.items())),
            "migrations_total": len(migration_records),
            "candidate_migrations": len(candidates),
            "filtered_files": len([p for p in cache_files if p.exists()]),
            "reused_files": reused,
        },
    )

    return {
        "archive_manifest": archive_manifest,
        "filtered_manifest": filtered_manifest,
        "migration_records": migration_records,
        "candidates": candidates,
        "cache_files": [path for path in cache_files if path.exists()],
        "ingest_stats": dict(sorted(ingest_stats.items())),
    }


def _iter_cache_lines(
    path: Path,
    stats: dict[str, int] | None = None,
) -> Iterator[tuple[int, bytes]]:
    for raw_line in iter_archive_lines(path):
        stripped = raw_line.strip()
        if not stripped:
            continue
        ts = extract_timestamp_line(stripped)
        if ts is None:
            try:
                event = _loads(stripped)
                ts = event.get("timestamp") if isinstance(event, dict) else None
            except Exception:
                if stats is not None:
                    stats["cache_malformed_json"] = (
                        stats.get("cache_malformed_json", 0) + 1
                    )
                continue
        if isinstance(ts, int):
            yield ts, stripped
        elif stats is not None:
            stats["cache_missing_timestamp"] = (
                stats.get("cache_missing_timestamp", 0) + 1
            )


def iter_filtered_raw_lines(
    cache_files: Iterable[Path],
    *,
    dedupe_window_ms: int = 300_000,
    stats: dict[str, int] | None = None,
) -> Iterator[bytes]:
    """K-way merge cache files chronologically, with bounded duplicate removal."""
    files = [Path(path) for path in cache_files if Path(path).is_file()]
    iterators = [_iter_cache_lines(path, stats) for path in files]
    heap: list[tuple[int, int, int, bytes]] = []
    for file_index, iterator in enumerate(iterators):
        try:
            ts, line = next(iterator)
        except StopIteration:
            continue
        heapq.heappush(heap, (ts, file_index, 0, line))
    seen: dict[bytes, int] = {}
    eviction: deque[tuple[int, bytes]] = deque()
    last_ts: int | None = None
    line_counter = 0
    while heap:
        ts, file_index, _seq, line = heapq.heappop(heap)
        line_counter += 1
        try:
            next_ts, next_line = next(iterators[file_index])
            heapq.heappush(
                heap, (next_ts, file_index, line_counter, next_line)
            )
        except StopIteration:
            pass
        if last_ts is not None and ts < last_ts:
            # Sorting keys guarantee this should not occur; keep the guard.
            raise CorpusIngestError(
                f"chronological merge went backwards: {ts} < {last_ts}"
            )
        last_ts = ts
        fingerprint = line_fingerprint(line)
        previous_ts = seen.get(fingerprint)
        if previous_ts is not None and ts - previous_ts <= dedupe_window_ms:
            continue
        seen[fingerprint] = ts
        eviction.append((ts, fingerprint))
        cutoff = ts - dedupe_window_ms
        while eviction and eviction[0][0] < cutoff:
            old_ts, old_fp = eviction.popleft()
            if seen.get(old_fp) == old_ts:
                seen.pop(old_fp, None)
        yield line


LEGACY_ALIAS_QUOTE_MINT = WSOL_MINT


def _apply_legacy_event_aliases(event: dict[str, Any]) -> dict[str, Any]:
    """Fill canonical SOL fields missing from older PumpAPI schemas.

    Older replay days expose ``price`` instead of ``priceSol`` and
    ``marketCapQuote`` instead of ``marketCapSol``. Those legacy fields are
    quote-denominated; only when ``quoteMint == WSOL_MINT`` are they identical
    to the canonical SOL-denominated fields. Non-WSOL events are left alone
    because converting their price/market cap to SOL would require a quote/SOL
    rate that the legacy record does not carry. Only missing canonical fields
    are filled; existing values are never overwritten and the filtered cache
    line on disk is left unchanged.
    """
    if event.get("quoteMint") != LEGACY_ALIAS_QUOTE_MINT:
        return event
    if event.get("priceSol") is None and event.get("price") is not None:
        event["priceSol"] = event["price"]
    if event.get("marketCapSol") is None and event.get("marketCapQuote") is not None:
        event["marketCapSol"] = event["marketCapQuote"]
    return event


def iter_filtered_raw_events(
    cache_files: Iterable[Path],
    *,
    dedupe_window_ms: int = 300_000,
    stats: Counter[str] | None = None,
) -> Iterator[dict[str, Any]]:
    """Stream raw candidate events from filtered caches in chronological order.

    Legacy field aliases are applied in memory for replay compatibility; the
    archive/cache bytes remain untouched.
    """
    for line in iter_filtered_raw_lines(
        cache_files, dedupe_window_ms=dedupe_window_ms, stats=stats
    ):
        try:
            event = _loads(line)
        except Exception:
            if stats is not None:
                stats["cache_malformed_json"] = (
                    stats.get("cache_malformed_json", 0) + 1
                )
            continue
        if not isinstance(event, dict):
            if stats is not None:
                stats["cache_non_object_json"] = (
                    stats.get("cache_non_object_json", 0) + 1
                )
            continue
        yield _apply_legacy_event_aliases(event)


def iter_normalized_candidate_events(
    cache_files: Iterable[Path],
    *,
    stats: NormalizationStats | None = None,
    dedupe_window_ms: int = 300_000,
) -> Iterator[dict[str, Any]]:
    for sequence, line in enumerate(
        iter_filtered_raw_lines(cache_files, dedupe_window_ms=dedupe_window_ms)
    ):
        try:
            event = _loads(line)
        except Exception:
            if stats is not None:
                stats.add("malformed_json_lines")
            continue
        if not isinstance(event, dict):
            if stats is not None:
                stats.add("non_object_json_lines")
            continue
        raw_event = event
        aliased_event = _apply_legacy_event_aliases(dict(event))
        normalized = normalize_event(aliased_event, stats=stats, sequence=sequence)
        if normalized is not None:
            normalized["raw_event"] = raw_event
            yield normalized


__all__ = [
    "ArchiveHour",
    "CorpusIngestError",
    "RELEVANT_FILTER_ACTIONS",
    "list_expected_hours",
    "sha256_file",
    "iter_archive_lines",
    "scan_migrations_worker",
    "filter_hour_worker",
    "qualifying_candidates",
    "candidate_interval_items",
    "ingest_corpus",
    "iter_filtered_raw_lines",
    "iter_filtered_raw_events",
    "iter_normalized_candidate_events",
]
