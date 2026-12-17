"""Tests for the pool-locked replay sensitivity script.

The script is a replay sensitivity study, not an executable PnL result. These
tests pin the fail-closed and accounting behaviour that the first draft got
wrong: missing pool ids, foreign/unknown prints, event age, stream ordering,
censoring and the canonical notional rule.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _load_script():
    spec = importlib.util.spec_from_file_location(
        "pool_latency_check", ROOT / "pool_latency_check.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_zst(path: Path, events: list[dict]) -> None:
    import zstandard

    payload = (
        "\n".join(json.dumps(e, separators=(",", ":")) for e in events) + "\n"
    ).encode()
    with path.open("wb") as fh:
        with zstandard.ZstdCompressor().stream_writer(fh) as writer:
            writer.write(payload)


def _migrate(ts=1_000_000, *, mint="MINT", pool_id="POOL-A", liquidity=40.0):
    event = {
        "action": "migrate",
        "mint": mint,
        "timestamp": ts,
        "quoteInPool": liquidity,
        "quoteMint": "So11111111111111111111111111111111111111112",
        "pool": "pump-amm",
        "marketCapSol": 400.0,
        "priceSol": 1.0,
    }
    if pool_id is not None:
        event["poolId"] = pool_id
    return event


def _buy(ts, px, *, mint="MINT", notional=1.0, pool_id="POOL-A"):
    event = {
        "action": "buy",
        "mint": mint,
        "timestamp": ts,
        "priceSol": px,
        "quoteAmount": notional,
        "quoteMint": "So11111111111111111111111111111111111111112",
    }
    if pool_id is not None:
        event["poolId"] = pool_id
    return event


class PoolLatencyCheckTests(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = _load_script()

    def test_canonical_notional_matches_lane(self) -> None:
        self.assertAlmostEqual(
            self.mod.canonical_notional_sol(
                {
                    "quoteAmount": 0.5,
                    "quoteMint": "So11111111111111111111111111111111111111112",
                }
            ),
            0.5,
        )
        self.assertAlmostEqual(
            self.mod.canonical_notional_sol(
                {
                    "quoteAmount": 2.0,
                    "quoteMint": "USDC",
                    "quotePriceSol": 0.004,
                }
            ),
            0.008,
        )
        self.assertAlmostEqual(
            self.mod.canonical_notional_sol(
                {"tokenAmount": 100.0, "priceSol": 0.01}
            ),
            1.0,
        )
        self.assertIsNone(self.mod.canonical_notional_sol({"quoteAmount": 0}))

    def test_missing_migration_pool_id_fails_closed_in_locked_mode(self) -> None:
        events = [
            _migrate(pool_id=None),
            _buy(1_000_100, 1.0, pool_id="POOL-A"),
            _buy(1_030_000, 2.0, pool_id="POOL-A"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "00.jsonl.zst"
            _write_zst(path, events)
            tracks, last_ts, counts = self.mod.collect(
                [str(path)],
                window_ms=45_000,
                entry_deadline_ms=150,
                min_notional_sol=0.01,
                keep_snapshots=False,
            )
        self.assertEqual(counts["missing_migration_pool_id"], 1)
        track = tracks["MINT"]
        self.assertEqual(track["pool_id"], "")
        # Locked rows must not match an empty migration pool to an event pool.
        locked_events = [e for e in track["events"] if e[4] == track["pool_id"]]
        self.assertEqual(locked_events, [])
        self.assertEqual(last_ts, 1_030_000)

    def test_collect_sorts_by_timestamp_and_rejects_negative_age(self) -> None:
        events = [
            _migrate(ts=1_000_000),
            _buy(1_000_200, 3.0),  # later ts, arrives first
            _buy(999_999, 9.0),  # pre-migration: negative age
            _buy(1_000_100, 1.0),
            _buy(1_000_300, 2.0),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "00.jsonl.zst"
            _write_zst(path, events)
            tracks, _last, counts = self.mod.collect(
                [str(path)],
                window_ms=45_000,
                entry_deadline_ms=150,
                min_notional_sol=0.01,
                keep_snapshots=False,
            )
        self.assertEqual(counts["negative_event_age"], 1)
        self.assertEqual(counts["out_of_order_lines"], 1)
        prices = [e[1] for e in tracks["MINT"]["events"]]
        self.assertEqual(prices, [1.0, 3.0, 2.0])

    def test_main_reports_locked_anypool_and_censoring(self) -> None:
        events = [
            # One trade with matching pool and a foreign print that must not
            # affect the locked mark.
            _migrate(ts=1_000_000, pool_id="POOL-A"),
            _buy(1_000_100, 1.0, notional=1.0, pool_id="POOL-A"),
            _buy(1_030_000, 2.0, notional=1.0, pool_id="POOL-A"),
            _buy(1_030_500, 50.0, notional=1.0, pool_id="POOL-B"),
            _buy(1_060_000, 2.0, notional=1.0, pool_id="POOL-A"),
            # Migration with no pool id: locked skips it, anypool includes it.
            _migrate(ts=1_000_000, mint="M2", pool_id=None),
            _buy(1_000_100, 1.0, mint="M2", notional=1.0, pool_id="POOL-A"),
            _buy(1_030_000, 2.0, mint="M2", notional=1.0, pool_id="POOL-A"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "00.jsonl.zst"
            _write_zst(path, events)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = self.mod.main([str(path)])
        self.assertEqual(rc, 0)
        text = out.getvalue()
        self.assertIn("migrations 2 (missing poolId: 1)", text)
        self.assertIn("locked  lat=   0ms cost=1.25% first=<10  n=   1", text)
        self.assertIn("anypool lat=   0ms cost=1.25% first=<10  n=   2", text)

    def test_main_counts_censored_missing_exit(self) -> None:
        events = [
            _migrate(ts=1_000_000),
            _buy(1_000_100, 1.0, notional=1.0),
            # No print after entry; the exit target falls past last_ts.
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "00.jsonl.zst"
            _write_zst(path, events)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = self.mod.main([str(path)])
        self.assertEqual(rc, 0)
        self.assertIn("censored=1", out.getvalue())


if __name__ == "__main__":
    unittest.main()
