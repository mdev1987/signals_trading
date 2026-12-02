"""Tests for the read-only Debot snapshot capture and its report."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import debot_snapshot
import debot_snapshot_report


def _detail_payload(
    *,
    mint: str = "Mint111",
    symbol: str = "TEST",
    liquidity: float = 45000.0,
    holders: int = 120,
    percent_5m: float = 0.12,
    volume_1h: float = 900.0,
    top10: float = 0.31,
    is_launched: bool = True,
) -> dict:
    return {
        "code": 0,
        "description": "success",
        "data": {
            "token": {
                "meta": {
                    "chain": "solana",
                    "address": mint,
                    "symbol": symbol,
                    "name": symbol,
                    "launchpad": "pump",
                    "creation_timestamp": 1_700_000_000,
                    "tags": ["pump"],
                },
                "social": {"twitter": "https://x.com/test"},
                "market": {"price": 0.0001, "market_cap": 100_000.0},
                "tags": ["pump"],
            },
            "pair": {
                "price": 0.0001,
                "volume": 12_000.0,
                "volume1h": volume_1h,
                "volume24h": 40_000.0,
                "buyTimes1h": 30,
                "sellTimes1h": 20,
                "percent1m": 0.01,
                "percent5m": percent_5m,
                "percent1h": 0.2,
                "percent24h": -0.1,
                "lastUpdateTime": 1_700_000_100,
            },
            "market_metrics": {
                "liquidity": liquidity,
                "total_liquidity": liquidity,
                "holders": holders,
                "mkt_cap": 100_000.0,
                "fdv": 120_000.0,
                "price": 0.0001,
                "tx_fees": 3.0,
                "update_time": 1_700_000_100,
                "metrics": {"1h": {"buy_wallets": 11, "sell_wallets": 7}},
            },
            "meme_progress": {"meme_progress": 1.0, "is_launched": is_launched},
            "top10_position": {"top10_position": top10, "top10_holders": [{}] * 10},
            "dev_info": {"developer": "dev", "position_clear": False},
            "safe_info": {"solana": {"is_mint_abandoned": 0}, "debot_trust": True},
            "pools": {
                "list": [
                    {"dex_name": "pump_swap", "liquidity": liquidity},
                    {"dex_name": "meteora_dlmm", "liquidity": 1000.0},
                ]
            },
        },
    }


def _write_jsonl(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(record) for record in records) + "\n", encoding="utf-8")


def test_compact_detail_extracts_fields() -> None:
    detail = debot_snapshot.compact_detail(_detail_payload(liquidity=45000.0, holders=120))
    assert detail["symbol"] == "TEST"
    assert detail["launchpad"] == "pump"
    assert detail["liquidity"] == 45000.0
    assert detail["holders"] == 120
    assert detail["percent_5m"] == pytest.approx(0.12)
    assert detail["top10_position"] == pytest.approx(0.31)
    assert detail["pool_count"] == 2
    assert detail["top_pool_dex"] == "pump_swap"
    assert detail["tags"] == ["pump"]
    assert detail["has_twitter"] is True
    assert detail["api_update_ts"] == 1_700_000_100


def test_build_snapshot_marks_pit_only_within_window() -> None:
    payload = _detail_payload()
    fresh = debot_snapshot.build_snapshot(
        payload, mint="Mint111", source="entry", captured_at_ms=10_000, entry_ts_ms=9_000
    )
    assert fresh["lag_ms"] == 1_000
    assert fresh["pit"] is True

    late = debot_snapshot.build_snapshot(
        payload, mint="Mint111", source="entry", captured_at_ms=100_000, entry_ts_ms=9_000
    )
    assert late["lag_ms"] == 91_000
    assert late["pit"] is False


def test_capture_mint_appends_and_error_is_recorded(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(
        debot_snapshot, "http_get_json", lambda url, timeout: _detail_payload(mint="MintA")
    )
    record = debot_snapshot.capture_mint(
        "MintA", out_dir=tmp_path, source="manual", clock=lambda: 5_000
    )
    assert record["record_type"] == "snapshot"
    assert record["mint"] == "MintA"
    assert record["pit"] is None
    lines = (tmp_path / debot_snapshot.SNAPSHOTS_FILE).read_text().splitlines()
    assert len(lines) == 1

    def boom(url: str, timeout: float) -> dict:
        raise debot_snapshot.SnapshotError("timed out")

    monkeypatch.setattr(debot_snapshot, "http_get_json", boom)
    error = debot_snapshot.capture_mint(
        "MintB", out_dir=tmp_path, source="manual", clock=lambda: 6_000
    )
    assert error["record_type"] == "error"
    assert "timed out" in error["reason"]
    assert len((tmp_path / debot_snapshot.SNAPSHOTS_FILE).read_text().splitlines()) == 2


def test_read_entry_rows_dedupes_first_occurrence(tmp_path) -> None:
    _write_jsonl(
        tmp_path / "entries.jsonl",
        [
            {"mint": "A", "entry_ts_ms": 100, "signal_ts_ms": 90},
            {"mint": "B", "entry_ts_ms": 200, "signal_ts_ms": 190},
            {"mint": "A", "entry_ts_ms": 300, "signal_ts_ms": 290},
        ],
    )
    rows = debot_snapshot.read_entry_rows(tmp_path)
    assert [row["mint"] for row in rows] == ["A", "B"]
    assert rows[0]["entry_ts_ms"] == 100


def test_follow_entries_skips_seen_and_late(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(
        debot_snapshot, "http_get_json", lambda url, timeout: _detail_payload(mint="B")
    )
    out = tmp_path / "debot"
    _write_jsonl(out / debot_snapshot.SNAPSHOTS_FILE, [{"record_type": "snapshot", "mint": "A"}])
    run = tmp_path / "run"
    _write_jsonl(
        run / "entries.jsonl",
        [
            {"mint": "A", "entry_ts_ms": 1_000},  # already seen
            {"mint": "B", "entry_ts_ms": 1_900},  # fresh
            {"mint": "C", "entry_ts_ms": 0},  # too late for a 500 ms window
        ],
    )
    written = debot_snapshot.follow_entries(
        run,
        out_dir=out,
        cycles=1,
        pit_max_lag_ms=500,
        clock=lambda: 2_000,
        sleep=lambda _seconds: None,
    )
    assert written == 1
    mints = debot_snapshot.seen_snapshot_mints(out / debot_snapshot.SNAPSHOTS_FILE)
    assert mints == {"A", "B"}
    records = [
        json.loads(line) for line in (out / debot_snapshot.SNAPSHOTS_FILE).read_text().splitlines()
    ]
    assert records[1]["record_type"] == "watcher"
    assert records[1]["entries_seen"] == 3


def test_capture_rank_and_heatmap_compact(tmp_path, monkeypatch) -> None:
    rank_payload = {
        "code": 0,
        "data": [
            {
                "address": "MintR",
                "symbol": "R",
                "activity_score": 0.5,
                "smart_wallet_online_count": 2,
                "smart_wallet_total_count": 9,
                "market_info": {"volume": 10.0, "swaps": 3, "percent_5m": 0.1},
                "pair_summary_info": {"liquidity": 25000.0},
            }
        ],
    }
    monkeypatch.setattr(debot_snapshot, "http_get_json", lambda url, timeout: rank_payload)
    rank = debot_snapshot.capture_rank(out_dir=tmp_path, clock=lambda: 1)
    assert rank["rows"][0]["mint"] == "MintR"
    assert rank["rows"][0]["smart_wallet_total_count"] == 9

    heatmap_payload = {
        "code": 0,
        "data": {
            "meta": {
                "signals": {
                    "MintH": {
                        "signal_count": 4,
                        "first_time": 10,
                        "first_price": 0.1,
                        "max_price": 0.4,
                        "max_price_gain": 3.0,
                        "token_level": "silver",
                    }
                }
            },
            "heatmap": [{"time": 0, "wallet_count": 5, "trade_volume": 1.0, "tokens": ["MintH"]}],
        },
    }
    monkeypatch.setattr(debot_snapshot, "http_get_json", lambda url, timeout: heatmap_payload)
    heatmap = debot_snapshot.capture_heatmap(out_dir=tmp_path, clock=lambda: 2)
    assert heatmap["tokens"][0]["mint"] == "MintH"
    assert heatmap["buckets"][0]["tokens"] == ["MintH"]


def test_report_coverage_and_split(tmp_path) -> None:
    run = tmp_path / "run"
    _write_jsonl(
        run / "entries.jsonl",
        [
            {"mint": "A", "entry_ts_ms": 1_000},
            {"mint": "B", "entry_ts_ms": 2_000},
            {"mint": "C", "entry_ts_ms": 3_000},
        ],
    )
    _write_jsonl(
        run / "trades.jsonl",
        [
            {"mint": "A", "pnl_sol": -0.099, "return_pct": -0.999, "exit_reason": "quote_guard"},
            {"mint": "B", "pnl_sol": 0.02, "return_pct": 0.20, "exit_reason": "take_profit"},
            {"mint": "C", "pnl_sol": None, "return_pct": None},
        ],
    )
    snapshots = tmp_path / "snapshots.jsonl"
    _write_jsonl(
        snapshots,
        [
            {
                "record_type": "snapshot",
                "mint": "A",
                "pit": True,
                "lag_ms": 1_200,
                "captured_at_ms": 2_200,
                "liquidity": 30_000.0,
                "holders": 50,
            },
            {
                "record_type": "snapshot",
                "mint": "B",
                "pit": True,
                "lag_ms": 900,
                "captured_at_ms": 2_900,
                "liquidity": 60_000.0,
                "holders": 400,
            },
            {
                "record_type": "snapshot",
                "mint": "C",
                "pit": False,
                "lag_ms": 900_000,
                "captured_at_ms": 900_000,
                "liquidity": 1.0,
            },
        ],
    )
    report = debot_snapshot_report.build_report(
        run, snapshots, rank_path=tmp_path / "none.jsonl", heatmap_path=tmp_path / "none.jsonl"
    )
    assert report["entries"]["unique_mints"] == 3
    assert report["snapshots"]["mints_pit"] == 2
    assert report["snapshots"]["pit_share"] == pytest.approx(2 / 3)
    assert report["closed_trades"] == {
        "with_pit_snapshot": 2,
        "catastrophic": 1,
        "catastrophic_share": pytest.approx(0.5),
    }
    liquidity = report["features"]["liquidity"]
    assert liquidity["sufficient"] is False  # only 1 per group
    assert liquidity["catastrophic"]["median"] == pytest.approx(30_000.0)
    assert liquidity["other"]["median"] == pytest.approx(60_000.0)

    markdown = debot_snapshot_report.render_markdown(report)
    assert "PIT share" in markdown
    assert "insufficient" not in markdown  # the column says yes/no
    assert "catastrophic" in markdown


def test_report_defaults_feed_paths_next_to_snapshots(tmp_path) -> None:
    run = tmp_path / "run"
    _write_jsonl(run / "entries.jsonl", [{"mint": "A", "entry_ts_ms": 1_000}])
    debot_dir = tmp_path / "debot"
    snapshots = debot_dir / "snapshots.jsonl"
    _write_jsonl(
        snapshots,
        [{"record_type": "snapshot", "mint": "A", "pit": True, "lag_ms": 500}],
    )
    _write_jsonl(
        debot_dir / "rank.jsonl",
        [{"record_type": "rank", "rows": [{"mint": "A"}, {"mint": "B"}]}],
    )
    report = debot_snapshot_report.build_report(run, snapshots)
    assert report["feeds"]["rank_latest"]["universe"] == 2
    assert report["feeds"]["rank_latest"]["overlap"] == 1
    assert report["feeds"]["heatmap"]["universe"] == 0
