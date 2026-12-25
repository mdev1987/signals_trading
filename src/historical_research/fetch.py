"""Optional read-only PumpAPI replay hourly downloader with verification.

Local archives are preferred. When downloading is requested, files stream in
bounded chunks with retries, a temporary ``.part`` file, SHA-256 manifest, and
a full Zstandard decompression integrity check before atomic replacement.
``aiohttp`` is used when installed; the synchronous urllib fallback is always
available and downloads in worker threads.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import zstandard

from .config import REPLAY_BASE_URL


class FetchError(RuntimeError):
    pass


def hour_url(
    day: str,
    hour: int,
    *,
    base_url: str = REPLAY_BASE_URL,
) -> str:
    year, month, day_of_month = day.split("-")
    return (
        f"{base_url.rstrip('/')}/{year}/{month}/{day_of_month}/"
        f"{int(hour):02d}.jsonl.zst"
    )


def verify_zst_file(path: Path) -> dict[str, Any]:
    """Fully stream-decompress a .zst file and return integrity counters."""
    lines = 0
    bytes_out = 0
    try:
        with path.open("rb") as raw:
            reader = zstandard.ZstdDecompressor().stream_reader(
                raw, read_across_frames=True
            )
            buffered = io.BufferedReader(reader, buffer_size=1 << 20)
            for line in buffered:
                lines += 1
                bytes_out += len(line)
    except Exception as exc:
        raise FetchError(
            f"archive failed Zstandard integrity verification: {path}: "
            f"{type(exc).__name__}: {exc}"
        ) from exc
    return {
        "lines": lines,
        "uncompressed_bytes": bytes_out,
        "verified": True,
    }


def sha256_file(path: Path, *, chunk_size: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def ensure_local_hour(
    manifest_entry: dict[str, Any],
    *,
    include_zst_verify: bool = False,
) -> dict[str, Any]:
    """Reuse a verified local archive, or fail closed if it changed."""
    path = Path(str(manifest_entry["path"]))
    if not path.is_file():
        raise FetchError(f"local archive missing: {path}")
    size = path.stat().st_size
    expected = manifest_entry.get("sha256")
    if manifest_entry.get("size") is not None and int(manifest_entry["size"]) != size:
        raise FetchError(
            f"local archive size mismatch: {path}: expected "
            f"{manifest_entry['size']} got {size}"
        )
    if expected:
        actual = sha256_file(path)
        if actual != expected:
            raise FetchError(
                f"local archive checksum mismatch: {path}: expected {expected} "
                f"got {actual}"
            )
    result = {
        "path": str(path),
        "size": size,
        "sha256": sha256_file(path) if not expected else expected,
        "reused_verified_local_copy": True,
    }
    if include_zst_verify:
        result.update(verify_zst_file(path))
    return result


def _download_sync_to_temp(
    url: str,
    temp_path: Path,
    *,
    timeout_s: float,
    chunk_size: int = 1 << 20,
) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "signals-trading-historical-research/1"},
    )
    digest = hashlib.sha256()
    size = 0
    with urllib.request.urlopen(request, timeout=timeout_s) as response:
        status = getattr(response, "status", None)
        if status is not None and int(status) != 200:
            raise FetchError(f"unexpected HTTP status {status} for {url}")
        with temp_path.open("wb") as handle:
            while True:
                chunk = response.read(chunk_size)
                if not chunk:
                    break
                handle.write(chunk)
                digest.update(chunk)
                size += len(chunk)
            handle.flush()
            os.fsync(handle.fileno())
    return {"size": size, "sha256": digest.hexdigest()}


async def fetch_hour_aiohttp(
    day: str,
    hour: int,
    destination: Path,
    *,
    base_url: str = REPLAY_BASE_URL,
    timeout_s: float = 60.0,
    chunk_size: int = 1 << 20,
) -> dict[str, Any]:
    """Stream one hourly archive with aiohttp (optional dependency)."""
    try:
        import aiohttp  # type: ignore
    except ImportError as exc:  # pragma: no cover - environment currently lacks it
        raise FetchError("aiohttp is not installed") from exc
    url = hour_url(day, hour, base_url=base_url)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp_path = destination.with_name(destination.name + ".part")
    digest = hashlib.sha256()
    size = 0
    timeout = aiohttp.ClientTimeout(total=timeout_s)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url) as response:
                if response.status != 200:
                    raise FetchError(
                        f"unexpected HTTP status {response.status} for {url}"
                    )
                with temp_path.open("wb") as handle:
                    async for chunk in response.content.iter_chunked(chunk_size):
                        handle.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
                    handle.flush()
                    os.fsync(handle.fileno())
    except FetchError:
        if temp_path.exists():
            temp_path.unlink()
        raise
    except Exception as exc:
        if temp_path.exists():
            temp_path.unlink()
        raise FetchError(f"aiohttp download failed for {url}: {exc}") from exc
    return _finalize_download(day, hour, destination, temp_path, size, digest.hexdigest())


def _finalize_download(
    day: str,
    hour: int,
    destination: Path,
    temp_path: Path,
    size: int,
    digest: str,
) -> dict[str, Any]:
    if size <= 0:
        temp_path.unlink(missing_ok=True)
        raise FetchError(f"downloaded empty archive for {day}/{hour:02d}")
    try:
        integrity = verify_zst_file(temp_path)
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise
    os.replace(temp_path, destination)
    return {
        "day": day,
        "hour": int(hour),
        "path": str(destination),
        "size": size,
        "sha256": digest,
        "verified_zstd": True,
        "integrity": integrity,
        "reused_verified_local_copy": False,
    }


def download_hour(
    day: str,
    hour: int,
    destination: Path,
    *,
    base_url: str = REPLAY_BASE_URL,
    retries: int = 4,
    backoff_s: float = 1.0,
    timeout_s: float = 60.0,
    use_aiohttp: bool = True,
) -> dict[str, Any]:
    """Download with bounded retries and atomic verified replacement."""
    url = hour_url(day, hour, base_url=base_url)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp_path = destination.with_name(destination.name + ".part")
    last_error: Exception | None = None
    for attempt in range(max(1, int(retries))):
        try:
            if use_aiohttp:
                try:
                    import aiohttp  # noqa: F401
                except ImportError:
                    use_aiohttp = False
            if use_aiohttp:
                return asyncio.run(
                    fetch_hour_aiohttp(
                        day,
                        hour,
                        destination,
                        base_url=base_url,
                        timeout_s=timeout_s,
                    )
                )
            if temp_path.exists():
                temp_path.unlink()
            result = _download_sync_to_temp(
                url, temp_path, timeout_s=timeout_s
            )
            return _finalize_download(
                day,
                hour,
                destination,
                temp_path,
                result["size"],
                result["sha256"],
            )
        except Exception as exc:
            last_error = exc
            if temp_path.exists():
                temp_path.unlink()
            if attempt + 1 < max(1, int(retries)):
                time.sleep(float(backoff_s) * (2**attempt))
    raise FetchError(
        f"failed to download {url} after {retries} attempts: {last_error}"
    )


__all__ = [
    "FetchError",
    "hour_url",
    "verify_zst_file",
    "sha256_file",
    "ensure_local_hour",
    "fetch_hour_aiohttp",
    "download_hour",
]
