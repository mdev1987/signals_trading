"""Heuristic same-token transaction clustering for suspected Jito bundles."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Iterable

from .config import BundleConfig


@dataclass(frozen=True, slots=True)
class BundleTransaction:
    mint: str
    timestamp_ms: int
    signature: str | None = None
    block: int | None = None
    action: str | None = None

    def tx_id(self) -> str:
        if self.signature:
            return self.signature
        return f"anon:{self.mint}:{self.timestamp_ms}:{self.action or ''}"


@dataclass(frozen=True, slots=True)
class BundleCluster:
    mint: str
    start_ts: int
    end_ts: int
    block: int | None
    tx_count: int
    signatures: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["signatures"] = list(self.signatures)
        return payload


def detect_bundle_clusters(
    transactions: Iterable[BundleTransaction],
    config: BundleConfig,
) -> list[BundleCluster]:
    """Cluster same-mint transactions separated by at most ``window_ms``.

    The heuristic is deliberately suspect-only: transactions are sorted
    chronologically per mint, clustered while the gap is inside the configured
    window (and, when configured, while the archive block is unchanged and the
    cluster span stays bounded). A cluster is reported once it contains at least
    ``min_transactions`` distinct transactions. Same-signature events are one
    transaction.
    """
    if not config.enabled:
        return []
    by_mint: dict[str, list[BundleTransaction]] = {}
    for item in transactions:
        if not item.mint:
            continue
        by_mint.setdefault(item.mint, []).append(item)

    clusters: list[BundleCluster] = []
    for mint, items in sorted(by_mint.items()):
        ordered = sorted(
            enumerate(items),
            key=lambda pair: (pair[1].timestamp_ms, pair[0]),
        )
        # Collapse multiple events sharing one signature into one transaction.
        seen_signatures: set[tuple[str, int]] = set()
        unique: list[BundleTransaction] = []
        for _, item in ordered:
            if item.signature:
                key = (item.signature, item.timestamp_ms)
                if key in seen_signatures:
                    continue
                seen_signatures.add(key)
            unique.append(item)

        current: list[BundleTransaction] = []

        def flush() -> None:
            if not current:
                return
            distinct = {item.tx_id() for item in current}
            if len(distinct) >= max(1, int(config.min_transactions)):
                signatures = tuple(
                    item.signature or item.tx_id() for item in current
                )
                blocks = {
                    item.block for item in current if item.block is not None
                }
                clusters.append(
                    BundleCluster(
                        mint=mint,
                        start_ts=min(item.timestamp_ms for item in current),
                        end_ts=max(item.timestamp_ms for item in current),
                        block=next(iter(blocks)) if len(blocks) == 1 else None,
                        tx_count=len(distinct),
                        signatures=signatures,
                    )
                )
            current.clear()

        for item in unique:
            if not current:
                current.append(item)
                continue
            previous = current[-1]
            gap_ok = (
                item.timestamp_ms - previous.timestamp_ms
                <= max(0, int(config.window_ms))
            )
            block_ok = not (
                config.require_same_block
                and item.block is not None
                and previous.block is not None
                and item.block != previous.block
            )
            span = item.timestamp_ms - current[0].timestamp_ms
            span_ok = config.max_span_ms <= 0 or span <= int(config.max_span_ms)
            if gap_ok and block_ok and span_ok:
                current.append(item)
            else:
                flush()
                current.append(item)
        flush()
    clusters.sort(key=lambda c: (c.start_ts, c.end_ts, c.mint))
    return clusters


def adjust_execution_timestamp(
    exec_ts: int,
    clusters: Iterable[BundleCluster],
    config: BundleConfig,
    *,
    mint: str | None = None,
) -> tuple[int, dict[str, Any] | None]:
    """Move an execution timestamp out of any suspected bundle cluster.

    The guard treats cluster boundaries inclusively: an order timestamp equal
    to the first or last transaction of a suspected cluster is moved to one
    millisecond after the cluster (and repeatedly if another cluster begins
    there). It never allows simulated insertion inside a suspected bundle.
    """
    original = int(exec_ts)
    if not config.enabled or not config.avoid_insertion:
        return original, None
    relevant = [
        cluster
        for cluster in clusters
        if mint is None or cluster.mint == mint
    ]
    if not relevant:
        return original, None
    touched: list[BundleCluster] = []
    adjusted = original
    changed = True
    while changed:
        changed = False
        for cluster in relevant:
            if cluster.start_ts <= adjusted <= cluster.end_ts:
                touched.append(cluster)
                adjusted = cluster.end_ts + 1
                changed = True
    if adjusted == original:
        return original, None
    return adjusted, {
        "original_ts": original,
        "adjusted_ts": adjusted,
        "deferral_ms": adjusted - original,
        "clusters_touched": [cluster.to_dict() for cluster in touched],
        "policy": "outside_suspected_bundle_cluster",
    }


__all__ = [
    "BundleTransaction",
    "BundleCluster",
    "detect_bundle_clusters",
    "adjust_execution_timestamp",
]
