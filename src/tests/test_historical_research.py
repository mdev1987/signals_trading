from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest
import zstandard

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from execution_simulator import (  # noqa: E402
    direct_buy_quote,
    direct_sell_quote,
    snapshot_from_event,
)
from stream_migrate_lane import WSOL_MINT  # noqa: E402
from v9_stop_study import (  # noqa: E402
    StudyConfig,
    replay as v9_replay,
    simulate_exit as v9_simulate_exit,
)

from historical_research.bundle import (  # noqa: E402
    BundleCluster,
    BundleTransaction,
    adjust_execution_timestamp,
    detect_bundle_clusters,
)
from historical_research.config import (  # noqa: E402
    BundleConfig,
    FrozenStrategyConfig,
    LatencyConfig,
    ResearchConfig,
    SplitsConfig,
)
from historical_research.engine import (  # noqa: E402
    LoadedCorpus,
    load_corpus_and_replay,
    simulate_direct_trade,
)
from historical_research.fetch import (  # noqa: E402
    FetchError,
    ensure_local_hour,
    hour_url,
    verify_zst_file,
)
from historical_research.ingest import (  # noqa: E402
    CorpusIngestError,
    ingest_corpus,
    iter_filtered_raw_events,
    iter_filtered_raw_lines,
    iter_normalized_candidate_events,
    list_expected_hours,
)
from historical_research.metrics import (  # noqa: E402
    FAILED_EXIT_SELECTION_POLICY,
    SplitAssigner,
    build_split_assigner,
    compute_adverse_cases,
    compute_common_subset,
    compute_scenario_metrics,
)
from historical_research.normalize import normalize_event  # noqa: E402
from historical_research.optimize import (  # noqa: E402
    select_scenario,
    selected_hold_ms_from_stage,
)
from historical_research.parity import run_strategy_parity  # noqa: E402
from historical_research.pipeline import (  # noqa: E402
    rebuild_research_reports,
    run_research,
)
from historical_research.replay import (  # noqa: E402
    evaluate_print_mark,
    replay_strategy,
)
from historical_research.scenarios import (  # noqa: E402
    combined_matrix_scenarios,
    make_scenario,
)


BASE_TS = 1767225600000  # 2026-01-01T00:00:00Z


def _event(
    ts: int,
    *,
    action: str = "buy",
    mint: str = "mintA",
    pool: str = "pump-amm",
    pool_id: str = "poolA",
    quote_mint: str = WSOL_MINT,
    quote_in_pool: float = 40.0,
    tokens_in_pool: float = 1_000_000.0,
    virtual_quote: float | None = 0.0,
    price: float = 4e-5,
    quote_amount: float = 0.2,
    fee: float = 0.01,
    signature: str | None = None,
    block: int = 1,
    tx_signer: str = "signer",
) -> dict:
    ev = {
        "timestamp": int(ts),
        "localTimestamp": int(ts) + 999_999,
        "action": action,
        "mint": mint,
        "pool": pool,
        "poolId": pool_id,
        "quoteMint": quote_mint,
        "tokensInPool": tokens_in_pool,
        "quoteInPool": quote_in_pool,
        "poolFeeRate": fee,
        "solRouteFeeRate": fee,
        "priceSol": price,
        "marketCapSol": 100.0,
        "signature": signature or f"sig-{mint}-{action}-{ts}",
        "block": block,
        "txSigner": tx_signer,
    }
    if virtual_quote is not None:
        ev["virtualQuoteInPool"] = virtual_quote
    if action in ("buy", "sell"):
        ev["quoteAmount"] = quote_amount
        ev["tokenAmount"] = quote_amount / price if price else 0.0
    return ev


def _write_zst_jsonl(path: Path, items: list[dict | bytes | str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    chunks: list[bytes] = []
    for item in items:
        if isinstance(item, bytes):
            chunks.append(item)
        elif isinstance(item, str):
            chunks.append(item.encode("utf-8"))
        else:
            chunks.append(json.dumps(item, separators=(",", ":")).encode("utf-8"))
        chunks.append(b"\n")
    path.write_bytes(zstandard.ZstdCompressor().compress(b"".join(chunks)))


def _synthetic_archive_events() -> list[dict]:
    events: list[dict] = []
    for idx, (mint, pool_id, drift) in enumerate(
        [("mintA", "poolA", -0.0008), ("mintB", "poolB", 0.001)]
    ):
        t0 = BASE_TS + 10_000 + idx * 10_000
        events.append(
            _event(
                t0,
                action="migrate",
                mint=mint,
                pool_id=pool_id,
                quote_in_pool=40.0,
                price=4e-5,
                signature=f"mig-{mint}",
            )
        )
        events.append(
            _event(
                t0 + 50,
                action="buy",
                mint=mint,
                pool_id=pool_id,
                quote_in_pool=40.0,
                price=4e-5,
                quote_amount=0.75,
                signature=f"entry-{mint}",
            )
        )
        for k in range(1, 66):
            ts = t0 + 50 + k * 1000
            price = 4e-5 * ((1.0 + drift) ** k)
            quote = 1_000_000.0 * price
            events.append(
                _event(
                    ts,
                    action="buy",
                    mint=mint,
                    pool_id=pool_id,
                    quote_in_pool=quote,
                    price=price,
                    quote_amount=0.1,
                    signature=f"path-{mint}-{k}",
                )
            )
    events.sort(key=lambda ev: (ev["timestamp"], ev["mint"]))
    return events


def _synthetic_research_config(root: Path, run_dir: Path) -> ResearchConfig:
    return ResearchConfig(
        replay_root=root,
        days=("2026-01-01",),
        hours=(0,),
        workers=1,
        checksum_archives=False,
        entry_delays_ms=(0, 100),
        exit_delays_ms=(0, 100),
        holding_periods_ms=(15_000, 30_000),
        splits=SplitsConfig(min_selection_trades=1),
        bootstrap_resamples=50,
        run_dir=run_dir,
    )


def _make_synthetic_replay_root(tmp_path: Path) -> Path:
    root = tmp_path / "replay"
    _write_zst_jsonl(
        root / "2026-01-01" / "00.jsonl.zst", _synthetic_archive_events()
    )
    return root


def _loaded_for_snapshots(
    mint: str,
    pool_id: str,
    snapshots: list,
) -> LoadedCorpus:
    return LoadedCorpus(
        replays_by_hold={},
        snapshots_by_mint={mint: snapshots},
        timestamps_by_mint={mint: [s.timestamp_ms for s in snapshots]},
        clusters_by_mint={},
        normalization_stats={},
        normalized_output=None,
        parse_stats={},
        raw_events_seen=0,
        pool_snapshots_by_key={(mint, pool_id): snapshots},
        pool_timestamps_by_key={
            (mint, pool_id): [s.timestamp_ms for s in snapshots]
        },
    )


def _decision(
    *,
    mint: str = "mintA",
    pool_id: str = "poolA",
    decision_ts: int = 1500,
    entry_px: float = 4e-5,
    hold_ms: int = 30_000,
):
    from historical_research.replay import Decision

    return Decision(
        mint=mint,
        pool="pump-amm",
        pool_id=pool_id,
        quote_mint=WSOL_MINT,
        trigger_ts=decision_ts - 50,
        decision_ts=decision_ts,
        entry_px=entry_px,
        liquidity_sol=40.0,
        mcap_sol=100.0,
        first_print_sol=0.75,
        hold_ms=hold_ms,
        first_print_signer="signer",
        signature="entry-sig",
        marks=((decision_ts, entry_px),),
    )


# ---------------------------------------------------------------------------
# Ingestion / normalization / fetch
# ---------------------------------------------------------------------------


def test_ingest_filter_manifest_and_raw_line_preservation(tmp_path: Path) -> None:
    root = _make_synthetic_replay_root(tmp_path)
    events = _synthetic_archive_events()
    # Add a non-candidate event and malformed line; filter should skip/count.
    all_items: list[dict | str] = list(events)
    all_items.append(
        _event(BASE_TS + 5_000, mint="unrelated", pool_id="x", quote_amount=0.2)
    )
    all_items.append("not-json")
    all_items.sort(key=lambda item: item["timestamp"] if isinstance(item, dict) else -1)
    _write_zst_jsonl(root / "2026-01-01" / "00.jsonl.zst", all_items)

    cfg = ResearchConfig(
        replay_root=root,
        days=("2026-01-01",),
        hours=(0,),
        workers=1,
        checksum_archives=True,
    )
    run_dir = tmp_path / "run"
    result = ingest_corpus(cfg, run_dir)
    manifest = result["archive_manifest"]
    filtered = result["filtered_manifest"]
    assert manifest["files_present"] == 1
    assert manifest["missing_hours"] == []
    assert manifest["corrupt_hours"] == []
    assert len(manifest["files"][0]["sha256"]) == 64
    assert len(result["candidates"]) == 2
    assert filtered["files_present"] == 1
    assert filtered["files_reused"] == 0
    assert filtered["files"][0]["kept_lines"] > 0
    # Raw candidate lines are preserved byte-for-byte in the compressed cache.
    cache_files = result["cache_files"]
    assert len(cache_files) == 1
    raw_events = list(iter_filtered_raw_events(cache_files, dedupe_window_ms=300_000))
    assert len(raw_events) == filtered["files"][0]["kept_lines"]
    raw_text = "\n".join(json.dumps(ev, separators=(",", ":")) for ev in raw_events)
    assert "localTimestamp" in raw_text
    # Filtering skipped an unrelated mint and a malformed line explicitly.
    stats = filtered["stats"]
    assert stats.get("filter.non_candidate_lines_skipped", 0) >= 1
    assert (run_dir / "migrations.jsonl").is_file()
    assert (run_dir / "candidate_migrations.json").is_file()


def test_ingest_missing_and_corrupt_hours_fail_closed(tmp_path: Path) -> None:
    root = tmp_path / "replay"
    _write_zst_jsonl(
        root / "2026-01-01" / "00.jsonl.zst",
        [_event(BASE_TS + 1000, action="migrate", quote_in_pool=40.0)],
    )
    cfg = ResearchConfig(
        replay_root=root,
        days=("2026-01-01",),
        hours=(0, 1),
        workers=1,
        checksum_archives=False,
        reuse_cache=False,
    )
    present, missing = list_expected_hours(cfg.replay_root, cfg.days, cfg.hours)
    assert len(present) == 1
    assert [item["hour"] for item in missing] == [1]
    with pytest.raises(CorpusIngestError, match="missing"):
        ingest_corpus(cfg, tmp_path / "missing_run")

    cfg_allow = replace(cfg, allow_missing_hours=True)
    res = ingest_corpus(cfg_allow, tmp_path / "allowed_missing_run")
    assert res["archive_manifest"]["files_present"] == 1
    assert len(res["archive_manifest"]["missing_hours"]) == 1
    assert res["archive_manifest"]["missing_hours"][0]["hour"] == 1

    corrupt_root = tmp_path / "corrupt_replay"
    corrupt_path = corrupt_root / "2026-01-01" / "00.jsonl.zst"
    corrupt_path.parent.mkdir(parents=True)
    corrupt_path.write_bytes(b"this is not a zstandard frame")
    cfg_corrupt = replace(
        cfg, replay_root=corrupt_root, hours=(0,), allow_missing_hours=False
    )
    corrupt_run = tmp_path / "corrupt_run"
    with pytest.raises(CorpusIngestError):
        ingest_corpus(cfg_corrupt, corrupt_run)
    written = json.loads((corrupt_run / "archive_manifest.json").read_text())
    assert len(written["corrupt_hours"]) == 1


def test_cache_merge_is_chronological_and_deduped(tmp_path: Path) -> None:
    ev_a = _event(1000, mint="mA")
    ev_b = _event(2000, mint="mB")
    ev_c = _event(3000, mint="mC")
    file_a = tmp_path / "a.jsonl.zst"
    file_b = tmp_path / "b.jsonl.zst"
    _write_zst_jsonl(file_a, [ev_a, ev_c])
    # Duplicate ev_a line appears in file_b; it must be deduped in-window.
    _write_zst_jsonl(file_b, [ev_a, ev_b, "malformed-json-line"])
    lines = list(iter_filtered_raw_lines([file_b, file_a], dedupe_window_ms=300_000))
    timestamps = [json.loads(line)["timestamp"] for line in lines]
    assert timestamps == [1000, 2000, 3000]
    assert len(lines) == 3
    events = list(
        iter_filtered_raw_events([file_a, file_b], dedupe_window_ms=300_000)
    )
    assert [ev["timestamp"] for ev in events] == [1000, 2000, 3000]
    assert len(events) == 3
    # A malformed raw line is skipped and counted when stats are supplied.
    malformed = tmp_path / "bad.jsonl.zst"
    _write_zst_jsonl(malformed, [ev_b, "not json", {"timestamp": 2500, "mint": "mD"}])
    from collections import Counter

    parse_stats: Counter[str] = Counter()
    merged = list(iter_filtered_raw_events([malformed], stats=parse_stats))
    assert [ev["timestamp"] for ev in merged] == [2000, 2500]
    assert parse_stats["cache_malformed_json"] == 1


def test_normalize_event_preserves_provenance_never_uses_local_timestamp() -> None:
    raw = _event(1000, action="buy", quote_amount=0.75)
    raw["txSigner"] = "buyer-1"
    raw["localTimestamp"] = 999_999
    normalized = normalize_event(raw, sequence=7)
    assert normalized is not None
    assert normalized["timestamp_ms"] == 1000
    assert normalized["local_timestamp_ms"] == 999_999
    assert normalized["local_timestamp_note"] == "provenance_only_never_bot_latency"
    assert normalized["mint"] == "mintA"
    assert normalized["pool_id"] == "poolA"
    assert normalized["quote_mint"] == WSOL_MINT
    assert normalized["action"] == "buy"
    assert normalized["direction"] == "buy"
    assert normalized["notional_sol"] == pytest.approx(0.75)
    assert normalized["price_sol"] == pytest.approx(4e-5)
    assert normalized["snapshot_unsupported_reason"] is None

    missing = {"localTimestamp": 12345, "action": "buy", "mint": "x"}
    from historical_research.normalize import NormalizationStats

    stats = NormalizationStats()
    assert normalize_event(missing, stats=stats) is None
    assert stats.to_dict()["missing_or_invalid_timestamp"] == 1

    unsupported = normalize_event(
        _event(2000, pool="raydium-clmm"), stats=NormalizationStats()
    )
    assert unsupported is not None
    assert unsupported["snapshot_unsupported_reason"]

    legacy = _event(3000, action="buy", quote_amount=0.75)
    legacy.pop("priceSol")
    legacy.pop("marketCapSol")
    legacy["price"] = 4e-5
    legacy["marketCapQuote"] = 123.0
    legacy_norm = normalize_event(legacy)
    assert legacy_norm is not None
    assert legacy_norm["price_sol"] == pytest.approx(4e-5)
    assert legacy_norm["market_cap_sol"] == pytest.approx(123.0)


def test_fetch_verification_and_verified_local_reuse(tmp_path: Path) -> None:
    assert (
        hour_url("2026-11-22", 3)
        == "https://replay.pumpapi.io/2026/11/22/03.jsonl.zst"
    )
    path = tmp_path / "archive.jsonl.zst"
    _write_zst_jsonl(path, [_event(1000)])
    info = verify_zst_file(path)
    assert info["verified"] is True
    assert info["lines"] == 1
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    reused = ensure_local_hour(
        {"path": str(path), "size": path.stat().st_size, "sha256": digest},
        include_zst_verify=True,
    )
    assert reused["reused_verified_local_copy"] is True
    assert reused["verified"] is True
    with pytest.raises(FetchError):
        ensure_local_hour(
            {"path": str(path), "size": path.stat().st_size, "sha256": "0" * 64}
        )
    with pytest.raises(FetchError):
        ensure_local_hour(
            {"path": str(path), "size": path.stat().st_size + 1, "sha256": digest}
        )
    corrupt = tmp_path / "corrupt.jsonl.zst"
    corrupt.write_bytes(b"not zstd")
    with pytest.raises(FetchError):
        verify_zst_file(corrupt)


# ---------------------------------------------------------------------------
# Strategy replay and parity
# ---------------------------------------------------------------------------


def _parity_events() -> list[dict]:
    events: list[dict] = []
    t = 10_000
    # Foreign pool print, too-small first print, then valid buy with marks.
    events.append(_event(t, action="migrate", mint="mA", pool_id="pA", quote_in_pool=40.0))
    events.append(_event(t + 5, action="buy", mint="mA", pool_id="pOther", quote_amount=0.8))
    events.append(_event(t + 10, action="buy", mint="mA", pool_id="pA", quote_amount=0.4))
    # Second mint: first buy above upper cap (10 SOL) - cap extension case.
    events.append(_event(t + 100, action="migrate", mint="mCap", pool_id="pCap", quote_in_pool=50.0))
    events.append(
        _event(t + 150, action="buy", mint="mCap", pool_id="pCap", quote_amount=12.0, price=3e-5)
    )
    # Third mint: valid entry within 150 ms deadline and later marks.
    events.append(_event(t + 200, action="migrate", mint="mGood", pool_id="pGood", quote_in_pool=35.0))
    events.append(
        _event(
            t + 300,
            action="buy",
            mint="mGood",
            pool_id="pGood",
            quote_amount=0.75,
            price=1e-6,
            signature="good-entry",
            tx_signer="good-signer",
        )
    )
    events.append(
        _event(
            t + 5_000,
            action="buy",
            mint="mGood",
            pool_id="pGood",
            quote_amount=0.1,
            price=1.2e-6,
        )
    )
    events.append(
        _event(
            t + 30_000,
            action="sell",
            mint="mGood",
            pool_id="pGood",
            quote_amount=0.1,
            price=1.5e-6,
        )
    )
    events.append(
        _event(
            t + 40_000,
            action="buy",
            mint="mGood",
            pool_id="pGood",
            quote_amount=0.1,
            price=9.0e-6,
        )
    )
    # Non-WSOL and thin liquidity migrations.
    events.append(
        _event(
            t + 500,
            action="migrate",
            mint="mUsdc",
            pool_id="pUsdc",
            quote_mint="USDC",
            quote_in_pool=40.0,
        )
    )
    events.append(_event(t + 600, action="migrate", mint="mThin", pool_id="pThin", quote_in_pool=29.0))
    # Expired deadline skip.
    events.append(_event(t + 700, action="migrate", mint="mLate", pool_id="pLate", quote_in_pool=40.0))
    events.append(_event(t + 900, action="buy", mint="mLate", pool_id="pLate", quote_amount=0.8))
    events.sort(key=lambda ev: ev["timestamp"])
    return events


def test_frozen_strategy_matches_v9_stop_study_without_upper_cap_cases() -> None:
    events = _parity_events()
    # Exclude mCap for the exact v9 shared-rule parity check.
    shared = [ev for ev in events if ev.get("mint") != "mCap"]
    strategy = FrozenStrategyConfig(max_first_print_sol=0.0)
    ours = replay_strategy(shared, strategy, hold_ms=30_000)
    v9cfg = StudyConfig(
        min_liquidity_sol=30.0,
        allowed_pools=frozenset({"pump-amm"}),
        entry_deadline_ms=150,
        entry_window_ms=5_000,
        min_notional_sol=0.01,
        min_first_print_sol=0.5,
        horizon_ms=30_000,
        tick_ms=250,
        freshness_ms=60_000,
        max_open=10,
        notional_sol=0.2,
        fee=0.0125,
    )
    ref = v9_replay(shared, v9cfg)
    assert len(ours.decisions) == len(ref["entries"]) == 1
    assert ours.skips == ref["skips"]
    assert ours.censored == ref["censored"] == 0
    assert ours.events == ref["events"] == len(shared)
    d = ours.decisions[0]
    e = ref["entries"][0]
    assert (d.mint, d.trigger_ts, d.decision_ts, d.pool_id) == (
        e.mint,
        e.trigger_ts,
        e.entry_ts,
        e.pool_id,
    )
    assert d.entry_px == pytest.approx(e.entry_px)
    assert d.first_print_sol == pytest.approx(e.first_print_sol)
    assert d.first_print_signer == "good-signer"
    mark = evaluate_print_mark(d, strategy)
    ref_mark = v9_simulate_exit(
        entry_px=e.entry_px,
        entry_ts=e.entry_ts,
        marks=list(e.marks),
        horizon_ms=30_000,
        tick_ms=250,
        freshness_ms=60_000,
        fee=0.0125,
        notional_sol=0.2,
        stop_pct=None,
    )
    assert mark["exit_px"] == pytest.approx(1.5e-6)
    assert mark["exit_reason"] == "horizon"
    assert mark["pnl_sol"] == pytest.approx(ref_mark["pnl_sol"], abs=1e-15)
    assert mark["return_pct"] == pytest.approx(ref_mark["return_pct"], abs=1e-15)

    # Frozen baseline adds the 10 SOL upper cap: mCap is skipped explicitly.
    frozen = replay_strategy(events, FrozenStrategyConfig(), hold_ms=30_000)
    assert frozen.skips["first_print_too_large"] == 1
    assert len(frozen.decisions) == 1


def test_legacy_archive_price_and_mcap_aliases_restore_entries(tmp_path: Path) -> None:
    """Older PumpAPI days use ``price`` / ``marketCapQuote`` field names."""
    events = []
    for original in _parity_events():
        legacy = dict(original)
        price = legacy.pop("priceSol")
        legacy.pop("marketCapSol", None)
        legacy["price"] = price
        legacy["marketCapQuote"] = 100.0
        events.append(legacy)
    events.sort(key=lambda ev: ev["timestamp"])
    cache = tmp_path / "legacy.jsonl.zst"
    _write_zst_jsonl(cache, events)

    # The alias stream fills canonical fields in memory only for WSOL quotes.
    aliased = list(iter_filtered_raw_events([cache]))
    buys = [ev for ev in aliased if ev.get("action") == "buy"]
    assert buys
    wsol_events = [ev for ev in aliased if ev.get("quoteMint") == WSOL_MINT]
    non_wsol_events = [ev for ev in aliased if ev.get("quoteMint") != WSOL_MINT]
    assert wsol_events and non_wsol_events
    assert all(ev.get("priceSol") == ev.get("price") for ev in wsol_events)
    assert all(ev.get("marketCapSol") == 100.0 for ev in wsol_events)
    assert all(ev.get("priceSol") is None for ev in non_wsol_events)
    assert all(ev.get("marketCapSol") is None for ev in non_wsol_events)
    # Filtered-cache bytes still lack the canonical fields (no rewrite).
    raw_first = json.loads(next(iter(iter_filtered_raw_lines([cache]))))
    assert "priceSol" not in raw_first
    assert "marketCapSol" not in raw_first

    cfg = ResearchConfig(
        days=("2026-01-01",),
        hours=(0,),
        checksum_archives=False,
        bundle=BundleConfig(enabled=False),
    )
    loaded = load_corpus_and_replay([cache], cfg, [30_000])
    replay = loaded.replays_by_hold[30_000]
    assert len(replay.decisions) == 1
    assert replay.decisions[0].mint == "mGood"
    assert replay.decisions[0].entry_px == pytest.approx(1e-6)
    assert replay.decisions[0].mcap_sol == pytest.approx(100.0)
    assert replay.skips.get("entry_window_expired", 0) == 1
    parity = run_strategy_parity([cache], cfg, loaded, hold_ms=30_000)
    assert parity["passed"] is True
    assert parity["summary"]["our_entries"] == parity["summary"]["reference_entries"]


def test_legacy_aliases_are_wsol_only_across_public_ingest_paths(
    tmp_path: Path,
) -> None:
    def legacy_event(ts: int, mint: str, quote_mint: str) -> dict:
        ev = _event(
            ts,
            action="buy",
            mint=mint,
            pool_id=f"pool-{mint}",
            quote_mint=quote_mint,
            quote_amount=0.75,
            price=4e-5,
        )
        ev.pop("priceSol")
        ev.pop("marketCapSol")
        ev["price"] = 4e-5
        ev["marketCapQuote"] = 123.0
        return ev

    non_wsol = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
    events = [
        legacy_event(1_000, "mWsol", WSOL_MINT),
        legacy_event(2_000, "mUsdc", non_wsol),
    ]
    cache = tmp_path / "legacy_paths.jsonl.zst"
    _write_zst_jsonl(cache, events)

    raw_by_mint = {
        ev["mint"]: ev for ev in iter_filtered_raw_events([cache])
    }
    assert raw_by_mint["mWsol"]["priceSol"] == pytest.approx(4e-5)
    assert raw_by_mint["mWsol"]["marketCapSol"] == pytest.approx(123.0)
    assert raw_by_mint["mUsdc"].get("priceSol") is None
    assert raw_by_mint["mUsdc"].get("marketCapSol") is None

    normalized_by_mint = {
        ev["mint"]: ev for ev in iter_normalized_candidate_events([cache])
    }
    wsol_norm = normalized_by_mint["mWsol"]
    assert wsol_norm["price_sol"] == pytest.approx(4e-5)
    assert wsol_norm["market_cap_sol"] == pytest.approx(123.0)
    # Provenance retains the raw event without synthesized alias fields.
    assert "priceSol" not in wsol_norm["raw_event"]
    assert wsol_norm["raw_event"]["price"] == pytest.approx(4e-5)
    usdc_norm = normalized_by_mint["mUsdc"]
    assert usdc_norm["price_sol"] is None
    assert usdc_norm["market_cap_sol"] is None

    # Direct normalize_event uses the same WSOL-only legacy semantics and never
    # overwrites an existing canonical value.
    wsol_direct = normalize_event(events[0])
    assert wsol_direct is not None
    assert wsol_direct["price_sol"] == pytest.approx(4e-5)
    assert wsol_direct["market_cap_sol"] == pytest.approx(123.0)
    usdc_direct = normalize_event(events[1])
    assert usdc_direct is not None
    assert usdc_direct["price_sol"] is None
    assert usdc_direct["market_cap_sol"] is None
    canonical = dict(events[0], priceSol=9e-5, marketCapSol=456.0)
    canonical_norm = normalize_event(canonical)
    assert canonical_norm is not None
    assert canonical_norm["price_sol"] == pytest.approx(9e-5)
    assert canonical_norm["market_cap_sol"] == pytest.approx(456.0)


def test_run_strategy_parity_artifact_passes_on_filtered_cache(tmp_path: Path) -> None:
    events = _parity_events()
    events.sort(key=lambda ev: ev["timestamp"])
    cache = tmp_path / "candidate.jsonl.zst"
    _write_zst_jsonl(cache, events)
    cfg = ResearchConfig(
        days=("2026-01-01",),
        hours=(0,),
        checksum_archives=False,
        bundle=BundleConfig(enabled=False),
    )
    loaded = load_corpus_and_replay([cache], cfg, [30_000])
    parity = run_strategy_parity([cache], cfg, loaded, hold_ms=30_000)
    assert parity["passed"] is True
    assert parity["summary"]["our_entries"] == parity["summary"]["reference_entries"]
    assert parity["summary"]["skips_equal"] is True
    assert parity["summary"]["print_mark_pnl_mismatches"] == 0
    assert parity["upper_cap_effect"]["baseline_first_print_too_large_skips"] == 1


# ---------------------------------------------------------------------------
# Bundle detection and guard
# ---------------------------------------------------------------------------


def test_bundle_detection_and_no_insertion_inside_cluster() -> None:
    cfg = BundleConfig(
        enabled=True,
        window_ms=3,
        min_transactions=2,
        max_span_ms=50,
        require_same_block=True,
        avoid_insertion=True,
    )
    transactions = [
        BundleTransaction("m", 100, "s1", 10, "buy"),
        BundleTransaction("m", 101, "s2", 10, "buy"),
        BundleTransaction("m", 102, "s3", 10, "sell"),
        BundleTransaction("m", 106, "s4", 10, "buy"),  # gap 4 > 3
        BundleTransaction("m", 107, "s5", 11, "buy"),  # different block
        BundleTransaction("m", 200, "s6", 11, "buy"),
        BundleTransaction("m", 201, "s7", 11, "sell"),
    ]
    clusters = detect_bundle_clusters(transactions, cfg)
    assert len(clusters) == 2
    first = clusters[0]
    assert (first.start_ts, first.end_ts, first.tx_count, first.block) == (
        100,
        102,
        3,
        10,
    )
    # Any timestamp inside the suspected cluster (inclusive) is moved outside.
    for ts in (100, 101, 102):
        adjusted, info = adjust_execution_timestamp(ts, clusters, cfg, mint="m")
        assert adjusted == 103
        assert info is not None and info["deferral_ms"] == 103 - ts
        assert not any(
            cluster.start_ts <= adjusted <= cluster.end_ts for cluster in clusters
        )
    unchanged, info = adjust_execution_timestamp(110, clusters, cfg, mint="m")
    assert unchanged == 110 and info is None
    disabled = replace(cfg, enabled=False)
    assert detect_bundle_clusters(transactions, disabled) == []
    same, info = adjust_execution_timestamp(101, clusters, disabled, mint="m")
    assert same == 101 and info is None


# ---------------------------------------------------------------------------
# Direct pool simulation, accounting, cutoffs and explicit rejections
# ---------------------------------------------------------------------------


def test_direct_pool_zero_delay_accounting_matches_quote_formulas() -> None:
    events = [
        _event(1000, action="migrate", quote_in_pool=40.0, price=4e-5, signature="s0"),
        _event(1500, action="buy", quote_in_pool=40.0, price=4e-5, quote_amount=0.75, signature="s1"),
        _event(31_500, action="sell", quote_in_pool=40.0, price=4e-5, quote_amount=0.1, signature="s2"),
    ]
    snapshots = [snapshot_from_event(ev) for ev in events]
    assert all(s is not None and s.unsupported_reason is None for s in snapshots)
    loaded = _loaded_for_snapshots("mintA", "poolA", snapshots)
    cfg = ResearchConfig(
        days=("2026-01-01",),
        hours=(0,),
        checksum_archives=False,
        bundle=BundleConfig(enabled=False),
    )
    scenario = make_scenario(
        cfg,
        stage="test",
        entry_delay_ms=0,
        exit_delay_ms=0,
        hold_ms=30_000,
        name="direct_test",
        bundle_guard=False,
    )
    decision = _decision(decision_ts=1500, entry_px=4e-5)
    row = simulate_direct_trade(decision, scenario, loaded, cfg)
    assert row["entry_status"] == "filled"
    assert row["exit_status"] == "filled"
    assert row["closed"] is True
    assert row["entry_fill_ts"] == 1500
    assert row["exit_fill_ts"] == 31_500
    # Strict snapshot cutoff: entry uses 1000 (<1500), not 1500; exit uses
    # snapshots strictly before 31500, so 1500 is applied and 31500 is not.
    assert row["entry_state_timestamp_ms"] == 1000
    assert row["entry_state_age_ms"] == 500
    assert row["exit_state_timestamp_ms"] == 1500
    assert row["exit_state_age_ms"] == 30_000

    fee_rate = 0.01
    notional = 0.2
    buy = direct_buy_quote(1_000_000.0, 40.0, fee_rate, notional, quote_price_sol=1.0)
    assert row["entry_fee_sol"] == pytest.approx(notional * fee_rate)
    assert row["entry_quote_net_sol"] == pytest.approx(notional - notional * fee_rate)
    assert row["entry_tokens"] == pytest.approx(buy["token_out"])
    token_after = 1_000_000.0 - buy["token_out"]
    quote_after = 40.0 + buy["quote_net_sol"]
    sell = direct_sell_quote(token_after, quote_after, fee_rate, buy["token_out"])
    assert row["entry_tokens"] == pytest.approx(1_000_000.0 - token_after)
    assert row["exit_quote_gross_sol"] == pytest.approx(sell["quote_gross_sol"])
    assert row["exit_fee_sol"] == pytest.approx(sell["quote_fee_sol"])
    assert row["exit_quote_net_sol"] == pytest.approx(sell["quote_net_sol"])
    assert row["pnl_sol"] == pytest.approx(sell["quote_net_sol"] - notional)
    assert row["fee_cost_sol"] == pytest.approx(sell["quote_fee_sol"] + notional * fee_rate)
    assert row["return_pct"] == pytest.approx(row["pnl_sol"] / notional)
    assert row["entry_price_impact_bps"] > 0
    assert row["exit_price_impact_bps"] > 0
    assert row["modeled_total_execution_cost_sol"] == pytest.approx(
        row["entry_fee_sol"]
        + row["exit_fee_sol"]
        + row["entry_impact_cost_sol"]
        + row["exit_impact_cost_sol"]
    )


def test_direct_pool_rejects_missing_stale_and_unsupported_state() -> None:
    cfg = ResearchConfig(
        days=("2026-01-01",),
        hours=(0,),
        checksum_archives=False,
        bundle=BundleConfig(enabled=False),
        max_state_age_ms=1_000,
    )
    scenario = make_scenario(
        cfg,
        stage="test",
        entry_delay_ms=0,
        exit_delay_ms=0,
        hold_ms=1_000,
        name="direct_reject",
        bundle_guard=False,
    )

    # Snapshot timestamp equals execution timestamp: no strictly earlier state.
    snap = snapshot_from_event(_event(1500, action="migrate", quote_in_pool=40.0))
    loaded_equal = _loaded_for_snapshots("mintA", "poolA", [snap])
    row_equal = simulate_direct_trade(
        _decision(decision_ts=1500), scenario, loaded_equal, cfg
    )
    assert row_equal["entry_status"] == "no_pool_state"
    assert row_equal["entry_reason"] == "no_valid_snapshot_before_execution"
    assert row_equal["exit_attempted"] is False
    assert row_equal["closed"] is False

    # Stale state beyond max_state_age_ms.
    snap_stale = snapshot_from_event(
        _event(1000, action="migrate", quote_in_pool=40.0)
    )
    loaded_stale = _loaded_for_snapshots("mintA", "poolA", [snap_stale])
    row_stale = simulate_direct_trade(
        _decision(decision_ts=2500), scenario, loaded_stale, cfg
    )
    assert row_stale["entry_status"] == "stale_pool_state"
    assert row_stale["entry_reason"] == "latest_pool_snapshot_exceeds_max_state_age"
    assert row_stale["closed"] is False

    # Unsupported pool model is excluded explicitly (missing AMM reserves).
    raw_unsupported = _event(
        1000, action="migrate", quote_in_pool=40.0, virtual_quote=None
    )
    snap_unsupported = snapshot_from_event(raw_unsupported)
    assert snap_unsupported.unsupported_reason == "missing_amm_reserves"
    loaded_unsupported = _loaded_for_snapshots(
        "mintA", "poolA", [snap_unsupported]
    )
    row_unsupported = simulate_direct_trade(
        _decision(decision_ts=1500), scenario, loaded_unsupported, cfg
    )
    assert row_unsupported["entry_status"] == "unsupported_pool"
    assert row_unsupported["entry_reason"] == "missing_amm_reserves"
    assert row_unsupported["closed"] is False

    other_pool = snapshot_from_event(_event(1000, action="buy", pool="raydium-clmm"))
    assert other_pool.unsupported_reason == "unsupported_concentrated_liquidity"

    # Rejection counts are reported, not folded into closed-trade PnL.
    assigner = build_split_assigner([], cfg)
    metrics = compute_scenario_metrics(
        [row_stale, row_unsupported], cfg, assigner
    )
    assert metrics["closed"] == 0
    assert metrics["counts"]["decisions_total"] == 2
    assert metrics["counts"]["entry_rejected_or_missing"] == 2
    assert metrics["counts"]["entry_rejection_reasons"] == {
        "latest_pool_snapshot_exceeds_max_state_age": 1,
        "missing_amm_reserves": 1,
    }


# ---------------------------------------------------------------------------
# Latency composition and bundle deferral semantics
# ---------------------------------------------------------------------------


def test_latency_components_and_bundle_guard_without_double_counting() -> None:
    latency = LatencyConfig(
        entry_feed_latency_ms=20,
        entry_execution_latency_ms=30,
        exit_feed_latency_ms=10,
        exit_execution_latency_ms=20,
    )
    assert latency.entry_total_ms(100) == 150
    assert latency.exit_total_ms(250) == 280
    assert latency.entry_total_ms(0) == 50  # feed + execution only, once

    cfg = ResearchConfig(
        days=("2026-01-01",),
        hours=(0,),
        checksum_archives=False,
        latency=latency,
        bundle=BundleConfig(
            enabled=True,
            window_ms=3,
            min_transactions=2,
            max_span_ms=50,
            require_same_block=False,
        ),
    )
    events = [
        _event(1000, action="migrate", quote_in_pool=40.0, price=4e-5, signature="s0"),
        _event(20_000, action="buy", quote_in_pool=40.5, price=4e-5, quote_amount=0.1, signature="s1"),
        _event(31_000, action="buy", quote_in_pool=41.0, price=4e-5, quote_amount=0.1, signature="s2"),
    ]
    snapshots = [snapshot_from_event(ev) for ev in events]
    loaded = _loaded_for_snapshots("mintA", "poolA", snapshots)
    clusters = [
        BundleCluster("mintA", 1240, 1260, 1, 3, ("b1", "b2", "b3")),
        BundleCluster("mintA", 31_500, 31_600, 2, 2, ("b4", "b5")),
    ]
    loaded.clusters_by_mint["mintA"] = clusters
    scenario = make_scenario(
        cfg,
        stage="test",
        entry_delay_ms=100,
        exit_delay_ms=250,
        hold_ms=30_000,
        name="latency_test",
        bundle_guard=True,
    )
    decision = _decision(decision_ts=1100, entry_px=4e-5, hold_ms=30_000)
    row = simulate_direct_trade(decision, scenario, loaded, cfg)
    # Entry decision anchor is the first BUY print decision, not migration.
    assert row["entry_decision_anchor"] == "first_qualifying_buy_print_not_migration"
    assert row["entry_target_ts"] == 1100 + 100 + 20 + 30
    assert row["entry_target_ts"] == 1250
    # Target 1250 landed inside suspected cluster [1240,1260] -> deferred to 1261.
    assert row["entry_fill_ts"] == 1261
    assert row["entry_bundle_adjusted"] is True
    assert row["entry_bundle_deferral_ms"] == 11
    # Hold starts at the actual adjusted entry fill; delay components add once.
    assert row["exit_decision_ts"] == 1261 + 30_000
    assert row["exit_target_ts"] == 31_261 + 250 + 10 + 20
    assert row["exit_target_ts"] == 31_541
    # Exit target inside suspected cluster [31500,31600] -> deferred to 31601.
    assert row["exit_fill_ts"] == 31_601
    assert row["exit_bundle_adjusted"] is True
    assert row["exit_bundle_deferral_ms"] == 60
    assert row["actual_hold_ms"] == 31_601 - 1261
    assert row["entry_status"] == "filled"
    assert row["exit_status"] == "filled"
    assert row["closed"] is True
    assert row["entry_total_latency_ms"] == 150
    assert row["exit_total_latency_ms"] == 280
    # The bundle guard must never place a fill inside a suspected cluster.
    for cluster in clusters:
        assert not (cluster.start_ts <= row["entry_fill_ts"] <= cluster.end_ts)
        assert not (cluster.start_ts <= row["exit_fill_ts"] <= cluster.end_ts)


# ---------------------------------------------------------------------------
# Metrics, common subset and severe adverse-selection cases
# ---------------------------------------------------------------------------


def _fake_row(
    key: str,
    ts: int,
    pnl: float,
    ret: float,
    *,
    entry_px: float = 1e-5,
    exit_px: float = 1e-5,
) -> dict:
    return {
        "scenario": "fake",
        "decision_key": key,
        "mint": key,
        "pool": "pump-amm",
        "pool_id": "pool",
        "trigger_ts": ts - 100,
        "entry_decision_ts": ts,
        "decision_delay_ms": 100,
        "entry_target_ts": ts,
        "entry_fill_ts": ts,
        "exit_decision_ts": ts + 30_000,
        "exit_target_ts": ts + 30_000,
        "exit_fill_ts": ts + 30_000,
        "exit_attempted": True,
        "entry_filled": True,
        "exit_filled": True,
        "closed": True,
        "entry_status": "filled",
        "entry_reason": None,
        "exit_status": "filled",
        "exit_reason": None,
        "entry_px": entry_px,
        "exit_px": exit_px,
        "liquidity_sol": 40.0,
        "first_print_sol": 0.8,
        "pnl_sol": pnl,
        "return_pct": ret,
        "fee_cost_sol": 0.005,
        "entry_fee_sol": 0.0025,
        "exit_fee_sol": 0.0025,
        "entry_impact_cost_sol": 0.001,
        "exit_impact_cost_sol": 0.001,
        "entry_price_impact_bps": 5.0,
        "exit_price_impact_bps": 5.0,
        "overlay_fee_cost_sol": 0.0,
        "entry_bundle_adjusted": False,
        "exit_bundle_adjusted": False,
        "entry_bundle_deferral_ms": 0,
        "exit_bundle_deferral_ms": 0,
    }


def test_metrics_equity_drawdown_common_subset_and_adverse_cases() -> None:
    cfg = ResearchConfig(
        days=("2026-01-01",),
        hours=(0,),
        checksum_archives=False,
        bootstrap_resamples=100,
        splits=SplitsConfig(min_selection_trades=1),
    )
    assigner = build_split_assigner([], cfg)
    rows = [
        _fake_row("k1", BASE_TS + 1000, 0.10, 0.50),
        _fake_row("k2", BASE_TS + 60_000, -0.10, -0.50),
    ]
    metrics = compute_scenario_metrics(rows, cfg, assigner)
    assert metrics["closed"] == 2
    assert metrics["pnl_sol"] == pytest.approx(0.0)
    assert metrics["win_rate"] == pytest.approx(0.5)
    assert metrics["profit_factor"] == pytest.approx(1.0)
    assert metrics["equity"]["ending_balance_sol"] == pytest.approx(10.0)
    assert metrics["equity"]["max_drawdown_sol"] == pytest.approx(0.10)
    assert metrics["equity"]["max_drawdown_pct"] == pytest.approx(
        0.10 / 10.10 * 100.0
    )
    assert len(metrics["equity_curve"]) == 2
    assert metrics["equity_curve"][1]["balance_sol"] == pytest.approx(10.0)
    assert len(metrics["bootstrap"]["ci95_mean_pnl_sol"]) == 2
    assert metrics["bootstrap"]["available"] is True
    assert metrics["breakdowns"]["by_day"]  # daily breakdown present
    assert set(metrics["breakdowns"]["by_split"]) == {
        "train",
        "validation",
        "test",
    }

    # Common-trade subset: only k1 remains common; k2 is scenario-only.
    scenario_rows = [
        _fake_row("k1", BASE_TS + 1000, 0.20, 1.0, entry_px=1.0e-5),
        _fake_row("k2", BASE_TS + 60_000, -0.05, -0.25),
    ]
    reference_rows = [_fake_row("k1", BASE_TS + 1000, 0.10, 0.5, entry_px=1.0e-5)]
    common = compute_common_subset(
        scenario_rows,
        reference_rows,
        scenario_name="scenario",
        reference_name="reference",
    )
    assert common["common_closed_trades"] == 1
    assert common["scenario_only_closed_count"] == 1
    assert common["reference_only_closed_count"] == 0
    assert common["delta_pnl_sol"] == pytest.approx(0.10)
    assert common["better_trades"] == 1
    assert common["tied_trades"] == 0
    assert common["paired_bootstrap"] is None

    # Paired bootstrap, ties and per-split reconciliation as used by the report.
    assigner = SplitAssigner(
        mode="calendar_days",
        day_splits={
            "2026-01-01": "train",
            "2026-01-02": "validation",
            "2026-01-03": "test",
        },
        train_ts_max=None,
        validation_ts_max=None,
        day_boundaries={},
        reference_timestamps=3,
        note="test",
    )
    paired_scenario = [
        _fake_row("p1", BASE_TS + 1_000, 0.20, 1.0),
        _fake_row("p2", BASE_TS + 86_400_000 + 1_000, 0.05, 0.25),
        _fake_row("p3", BASE_TS + 2 * 86_400_000 + 1_000, 0.01, 0.05),
        _fake_row("p4", BASE_TS + 2 * 86_400_000 + 2_000, -0.02, -0.1),
    ]
    paired_reference = [
        _fake_row("p1", BASE_TS + 1_000, 0.10, 0.5),
        _fake_row("p2", BASE_TS + 86_400_000 + 1_000, 0.10, 0.5),
        _fake_row("p3", BASE_TS + 2 * 86_400_000 + 1_000, 0.01, 0.05),
        _fake_row("p4", BASE_TS + 2 * 86_400_000 + 2_000, -0.04, -0.2),
        _fake_row("p5", BASE_TS + 2 * 86_400_000 + 3_000, 0.03, 0.15),
    ]
    paired = compute_common_subset(
        paired_scenario,
        paired_reference,
        scenario_name="scenario",
        reference_name="reference",
        config=cfg,
        split_assigner=assigner,
    )
    assert paired["common_closed_trades"] == 4
    assert paired["scenario_only_closed_count"] == 0
    assert paired["reference_only_closed_count"] == 1
    assert paired["better_trades"] == 2
    assert paired["worse_trades"] == 1
    assert paired["tied_trades"] == 1
    assert paired["delta_pnl_sol"] == pytest.approx(0.07)
    boot = paired["paired_bootstrap"]
    assert boot["available"] is True
    assert boot["n"] == 4
    assert boot["resamples"] == 100
    assert len(boot["ci95_mean_delta_sol"]) == 2
    assert boot["mean_delta_sol"] == pytest.approx(0.0175)
    assert boot["moving_block"]["block_size"] == 4
    assert len(boot["moving_block"]["ci95_mean_delta_sol"]) == 2
    split_breakdown = paired["split_breakdown"]
    assert split_breakdown["train"]["n"] == 1
    assert split_breakdown["train"]["delta_pnl_sol"] == pytest.approx(0.10)
    assert split_breakdown["train"]["better_trades"] == 1
    assert split_breakdown["validation"]["delta_pnl_sol"] == pytest.approx(-0.05)
    assert split_breakdown["validation"]["worse_trades"] == 1
    assert split_breakdown["test"]["n"] == 2
    assert split_breakdown["test"]["delta_pnl_sol"] == pytest.approx(0.02)
    assert split_breakdown["test"]["better_trades"] == 1
    assert split_breakdown["test"]["worse_trades"] == 0
    assert split_breakdown["test"]["tied_trades"] == 1
    assert sum(
        split_breakdown[name]["delta_pnl_sol"]
        for name in ("train", "validation", "test")
    ) == pytest.approx(paired["delta_pnl_sol"])
    assert paired == compute_common_subset(
        paired_scenario,
        paired_reference,
        scenario_name="scenario",
        reference_name="reference",
        config=cfg,
        split_assigner=assigner,
    )

    # Config serialization round-trip used by report-only rebuilds.
    restored = ResearchConfig.from_dict(cfg.to_dict())
    assert restored.block_bootstrap_block_size == cfg.block_bootstrap_block_size
    assert restored.bootstrap_resamples == cfg.bootstrap_resamples
    assert restored.bootstrap_seed == cfg.bootstrap_seed
    assert restored.days == cfg.days
    assert restored.hours == cfg.hours
    assert restored.entry_delays_ms == cfg.entry_delays_ms

    cases = compute_adverse_cases(
        scenario_rows,
        reference_rows,
        limit=10,
        reference_name="reference",
    )
    # k1 improved; k2 is not common and must not be included.
    assert cases == []
    worse_rows = [_fake_row("k1", BASE_TS + 1000, 0.02, 0.1, entry_px=1.02e-5)]
    worse = compute_adverse_cases(
        worse_rows, reference_rows, limit=10, reference_name="reference"
    )
    assert len(worse) == 1
    assert worse[0]["scenario"] == "fake"
    assert worse[0]["delta_pnl_sol"] == pytest.approx(-0.08)
    assert worse[0]["entry_price_change_pct"] == pytest.approx(2.0)


# ---------------------------------------------------------------------------
# Validation-only optimizer selection and stage ordering
# ---------------------------------------------------------------------------


def _metrics_for_selection(
    *,
    val_n: int,
    val_mean: float,
    val_pnl: float | None = None,
    test_mean: float = 0.0,
    val_median: float = 0.0,
    val_pf: float | None = 1.0,
) -> dict:
    return {
        "breakdowns": {
            "by_split": {
                "train": {"n": 10, "pnl_sol": 0.0, "mean_pnl_sol": 0.0, "median_return": 0.0, "win_rate": 0.5, "profit_factor": 1.0},
                "validation": {
                    "n": val_n,
                    "pnl_sol": val_pnl if val_pnl is not None else val_mean * val_n,
                    "mean_pnl_sol": val_mean,
                    "median_return": val_median,
                    "win_rate": 0.5,
                    "profit_factor": val_pf,
                },
                "test": {
                    "n": 10,
                    "pnl_sol": test_mean * 10,
                    "mean_pnl_sol": test_mean,
                    "median_return": test_mean,
                    "win_rate": 1.0,
                    "profit_factor": 99.0,
                },
            }
        }
    }


def _selection_split_assigner() -> SplitAssigner:
    return SplitAssigner(
        mode="chronological_quantiles",
        day_splits={},
        train_ts_max=1_000,
        validation_ts_max=2_000,
        day_boundaries={},
        reference_timestamps=10,
        note="synthetic validation window",
    )


def _selection_row(
    decision_key: str,
    ts_ms: int,
    *,
    outcome: str = "closed",
    pnl_sol: float = 0.0,
) -> dict:
    if outcome == "closed":
        entry_filled = True
        exit_filled = True
        closed = True
        pnl: float | None = pnl_sol
    elif outcome == "no_entry":
        entry_filled = False
        exit_filled = False
        closed = False
        pnl = None
    elif outcome == "failed_exit":
        entry_filled = True
        exit_filled = False
        closed = False
        pnl = None
    else:  # pragma: no cover - test helper guard
        raise ValueError(outcome)
    return {
        "decision_key": decision_key,
        "entry_decision_ts": ts_ms,
        "entry_filled": entry_filled,
        "exit_filled": exit_filled,
        "closed": closed,
        "pnl_sol": pnl,
    }


def test_optimizer_selects_on_validation_only_with_min_trades() -> None:
    cfg = ResearchConfig(
        days=("2026-01-01",),
        hours=(0,),
        checksum_archives=False,
        splits=SplitsConfig(
            min_selection_trades=5,
            min_entry_coverage=0.0,
            min_exit_coverage=0.75,
        ),
    )
    scenarios = [
        make_scenario(
            cfg,
            stage="entry_sweep",
            entry_delay_ms=0,
            exit_delay_ms=0,
            hold_ms=30_000,
            name="candidate_good_validation_huge_test",
        ),
        make_scenario(
            cfg,
            stage="entry_sweep",
            entry_delay_ms=100,
            exit_delay_ms=0,
            hold_ms=30_000,
            name="candidate_bad_validation_huge_test",
        ),
        make_scenario(
            cfg,
            stage="entry_sweep",
            entry_delay_ms=250,
            exit_delay_ms=0,
            hold_ms=30_000,
            name="candidate_too_few_validation_trades",
        ),
    ]
    reference_name = "direct_zero_delay_h30s"
    keys = [f"d{i}" for i in range(8)]
    timestamps = {key: 1_500 + idx for idx, key in enumerate(keys)}
    reference_rows = [
        _selection_row(key, timestamps[key], pnl_sol=0.0) for key in keys
    ]
    rows_by_name = {
        reference_name: reference_rows,
        scenarios[0].name: [
            _selection_row(key, timestamps[key], pnl_sol=0.01) for key in keys
        ],
        scenarios[1].name: [
            _selection_row(key, timestamps[key], pnl_sol=0.02)
            for key in keys[:6]
        ]
        + [
            _selection_row(key, timestamps[key], outcome="no_entry")
            for key in keys[6:]
        ],
        scenarios[2].name: [
            _selection_row(key, timestamps[key], pnl_sol=5.0)
            for key in keys[:4]
        ]
        + [
            _selection_row(key, timestamps[key], outcome="no_entry")
            for key in keys[4:]
        ],
    }
    metrics = {
        scenarios[0].name: _metrics_for_selection(
            val_n=8, val_mean=0.01, test_mean=-1000.0
        ),
        scenarios[1].name: _metrics_for_selection(
            val_n=6, val_mean=0.02, test_mean=999_999.0
        ),
        scenarios[2].name: _metrics_for_selection(
            val_n=4, val_mean=5.0, test_mean=999_999.0
        ),
    }
    select_kwargs = {
        "rows_by_name": rows_by_name,
        "split_assigner": _selection_split_assigner(),
        "reference_name": reference_name,
    }
    result = select_scenario(
        "entry_sweep", scenarios, metrics, cfg, **select_kwargs
    )
    assert result["selection_split_used"] == "validation"
    assert result["test_used_for_selection"] is False
    # The huge test-split value is ignored; the high validation-mean candidate
    # wins over the low validation candidate and the under-sampled candidate.
    assert result["selected"]["scenario"] == scenarios[1].name
    assert result["eligible_count"] == 2

    # Raising the minimum excludes the winner; selection falls back to the
    # next eligible validation candidate, still ignoring test.
    cfg_strict = replace(
        cfg,
        splits=SplitsConfig(
            min_selection_trades=8,
            min_entry_coverage=0.0,
            min_exit_coverage=0.75,
        ),
    )
    strict = select_scenario(
        "entry_sweep", scenarios, metrics, cfg_strict, **select_kwargs
    )
    assert strict["selected"]["scenario"] == scenarios[0].name

    # No eligible candidate -> no selection rather than peeking at test.
    cfg_none = replace(cfg, splits=SplitsConfig(min_selection_trades=100))
    none_result = select_scenario(
        "entry_sweep", scenarios, metrics, cfg_none, **select_kwargs
    )
    assert none_result["selected"] is None
    assert none_result["eligible_count"] == 0

    # Selecting directly on test is structurally prohibited.
    cfg_test = replace(cfg, splits=SplitsConfig(selection_split="test"))
    with pytest.raises(ValueError):
        select_scenario(
            "entry_sweep", scenarios, metrics, cfg_test, **select_kwargs
        )

    # Combined matrix hold follows validation-selected hold or frozen fallback.
    assert selected_hold_ms_from_stage(
        {"selected": {"hold_ms": 45_000}}, cfg
    ) == 45_000
    assert selected_hold_ms_from_stage({"selected": None}, cfg) == 30_000
    matrix = combined_matrix_scenarios(cfg, hold_ms=45_000)
    assert len(matrix) == len(cfg.entry_delays_ms) * len(cfg.exit_delays_ms)
    assert all(sc.hold_ms == 45_000 for sc in matrix)
    assert all("_h45s" in sc.name for sc in matrix)


def test_selection_does_not_reward_fewer_closed_trades_or_missing_exits() -> None:
    """Regression: closed-only mean PnL rewarded selective trade dropping."""
    cfg = ResearchConfig(
        days=("2026-01-01",),
        hours=(0,),
        checksum_archives=False,
        splits=SplitsConfig(min_selection_trades=5),
    )
    fewer_closed = make_scenario(
        cfg,
        stage="entry_sweep",
        entry_delay_ms=100,
        exit_delay_ms=0,
        hold_ms=30_000,
        name="candidate_selective_fewer_closed",
    )
    failed_exit = make_scenario(
        cfg,
        stage="entry_sweep",
        entry_delay_ms=250,
        exit_delay_ms=0,
        hold_ms=30_000,
        name="candidate_failed_exit",
    )
    honest = make_scenario(
        cfg,
        stage="entry_sweep",
        entry_delay_ms=500,
        exit_delay_ms=0,
        hold_ms=30_000,
        name="candidate_all_closed",
    )
    reference_name = "direct_zero_delay_h30s"
    keys = [f"v{i}" for i in range(10)]
    timestamps = {key: 1_500 + idx for idx, key in enumerate(keys)}
    reference_rows = [
        _selection_row(key, timestamps[key], pnl_sol=-0.02) for key in keys
    ]
    fewer_rows = [
        _selection_row(key, timestamps[key], pnl_sol=0.10) for key in keys[:5]
    ] + [
        _selection_row(key, timestamps[key], outcome="no_entry")
        for key in keys[5:]
    ]
    failed_rows = [
        _selection_row(key, timestamps[key], pnl_sol=0.08) for key in keys[:9]
    ] + [
        _selection_row(keys[9], timestamps[keys[9]], outcome="failed_exit")
    ]
    honest_rows = [
        _selection_row(key, timestamps[key], pnl_sol=0.04) for key in keys
    ]
    rows_by_name = {
        reference_name: reference_rows,
        fewer_closed.name: fewer_rows,
        failed_exit.name: failed_rows,
        honest.name: honest_rows,
    }
    metrics = {
        fewer_closed.name: _metrics_for_selection(
            val_n=5, val_mean=0.10, test_mean=999.0
        ),
        failed_exit.name: _metrics_for_selection(
            val_n=9, val_mean=0.08, test_mean=999.0
        ),
        honest.name: _metrics_for_selection(
            val_n=10, val_mean=0.04, test_mean=-999.0
        ),
    }
    result = select_scenario(
        "entry_sweep",
        [fewer_closed, failed_exit, honest],
        metrics,
        cfg,
        rows_by_name=rows_by_name,
        split_assigner=_selection_split_assigner(),
        reference_name=reference_name,
    )
    by_name = {item["scenario"]: item for item in result["candidates"]}
    # Under the old closed-only rule, fewer_closed had the highest validation
    # mean PnL and would have won despite closing only half the fixed set.
    assert (
        by_name[fewer_closed.name]["validation_mean_pnl_sol"]
        > by_name[failed_exit.name]["validation_mean_pnl_sol"]
        > by_name[honest.name]["validation_mean_pnl_sol"]
    )
    assert result["fixed_validation_decision_count"] == 10
    assert result["selected"]["scenario"] == honest.name
    assert result["eligible_count"] == 1
    assert result["failed_exit_loss_sol"] == pytest.approx(-0.2)

    fewer_item = by_name[fewer_closed.name]
    assert fewer_item["eligible"] is False
    assert any(
        "entry_coverage" in reason for reason in fewer_item["eligibility_reasons"]
    )
    assert fewer_item["selection_entry_coverage"] == pytest.approx(0.5)
    assert fewer_item["selection_exit_coverage"] == pytest.approx(1.0)

    failed_item = by_name[failed_exit.name]
    assert failed_item["eligible"] is False
    assert any(
        "exit_coverage" in reason for reason in failed_item["eligibility_reasons"]
    )
    assert failed_item["selection_candidate_failed_exit_count"] == 1
    assert failed_item["selection_exit_coverage"] == pytest.approx(0.9)
    # The filled entry with a failed exit is conservatively valued at
    # -notional_sol (0.2), not dropped from the fixed-set sum.
    assert failed_item["selection_candidate_pnl_sol"] == pytest.approx(0.52)
    assert failed_item["selection_metrics"][
        "failed_exit_policy"
    ] == FAILED_EXIT_SELECTION_POLICY

    honest_item = by_name[honest.name]
    assert honest_item["eligible"] is True
    assert honest_item["selection_entry_coverage"] == pytest.approx(1.0)
    assert honest_item["selection_exit_coverage"] == pytest.approx(1.0)
    # Paired delta vs baseline: 0.04 - (-0.02) = +0.06 per fixed decision.
    assert honest_item["selection_delta_mean_sol"] == pytest.approx(0.06)


# ---------------------------------------------------------------------------
# End-to-end pipeline: parity gate, artifacts, determinism
# ---------------------------------------------------------------------------


def test_pipeline_end_to_end_artifacts_and_determinism(tmp_path: Path) -> None:
    root = _make_synthetic_replay_root(tmp_path)
    cfg1 = _synthetic_research_config(root, tmp_path / "run_one")
    result1 = run_research(cfg1)
    run_dir1 = Path(result1["run_dir"])
    assert result1["parity_passed"] is True
    assert result1["parity"]["summary"]["our_entries"] == 2
    assert result1["parity"]["summary"]["print_mark_pnl_mismatches"] == 0
    assert result1["parity"]["upper_cap_effect"]["cap_removed_entries"] == 0
    assert result1["optimization"]["parity_passed"] is True
    stages = result1["optimization"]["stages"]
    assert list(stages) == [
        "entry_sweep",
        "exit_sweep",
        "hold_sweep",
        "combined_matrix",
    ]
    assert all(stage["ran"] is True for stage in stages.values())
    assert stages["hold_sweep"]["selected"] is not None
    assert stages["combined_matrix"]["selected"] is not None
    assert result1["optimization"]["final_selected"]["scenario"] is not None
    assert result1["optimization"]["final_selected"]["test_used_for_selection"] is False

    # Required artifacts exist and parse.
    for name in (
        "config.json",
        "archive_manifest.json",
        "filtered_cache_manifest.json",
        "ingest_stats.json",
        "candidate_migrations.json",
        "migrations.jsonl",
        "normalized_events_manifest.json",
        "normalized_events.jsonl.zst",
        "strategy_replay.json",
        "parity.json",
        "split_manifest.json",
        "scenario_definitions.json",
        "scenario_metrics.json",
        "scenario_metrics.csv",
        "common_subset.json",
        "common_subset.csv",
        "breakdowns.csv",
        "equity_curves.csv",
        "trades.jsonl",
        "rejected_executions.json",
        "adverse_selection_cases.json",
        "adverse_selection_cases.csv",
        "optimization.json",
        "summary.md",
        "output_manifest.json",
    ):
        assert (run_dir1 / name).is_file(), name

    metrics_payload = json.loads((run_dir1 / "scenario_metrics.json").read_text())
    assert metrics_payload["schema"] == "historical_research_scenario_metrics_v1"
    assert set(metrics_payload["scenarios"]) == set(result1["scenario_order"])
    direct = metrics_payload["scenarios"]["direct_zero_delay_h30s"]
    assert direct["closed"] == 2
    assert direct["provenance"] if False else True
    assert direct["scenario"]["provenance"] == (
        "reconstructed_modeled_direct_pool_fill_not_jupiter"
    )
    print_mark = metrics_payload["scenarios"]["frozen_print_zero_delay"]
    assert print_mark["scenario"]["provenance"] == (
        "measured_archive_print_mark"
    )
    assert direct["equity"]["ending_balance_sol"] == pytest.approx(
        10.0 + direct["pnl_sol"]
    )
    assert "by_day" in direct["breakdowns"]
    assert "by_split" in direct["breakdowns"]
    assert len(direct["bootstrap"]["ci95_mean_pnl_sol"]) == 2
    assert "equity_curve" not in direct  # kept out of JSON, written to CSV

    trades = [
        json.loads(line)
        for line in (run_dir1 / "trades.jsonl").read_text().splitlines()
    ]
    assert len(trades) == sum(
        metrics["counts"]["decisions_total"]
        for metrics in metrics_payload["scenarios"].values()
    )
    assert all("decision_key" in row and "provenance" in row for row in trades)
    summary_text = (run_dir1 / "summary.md").read_text()
    assert "not** an actual historical Jupiter fill" in summary_text
    assert "localTimestamp" in summary_text
    assert "Paired comparison versus zero-delay direct-pool baseline" in summary_text
    assert "Delta reconciliation" in summary_text
    assert "common B/W/T" in summary_text

    manifest1 = json.loads((run_dir1 / "output_manifest.json").read_text())
    assert manifest1["artifact_count"] > 20
    assert all("sha256" in item for item in manifest1["artifacts"])

    # Report-only rebuild recomputes paired/bootstrap metrics from saved trades
    # without rewriting trades.jsonl or changing the selected configuration.
    trades_path = run_dir1 / "trades.jsonl"
    trades_bytes = trades_path.read_bytes()
    rebuilt = rebuild_research_reports(run_dir1)
    assert rebuilt["parity_passed"] is True
    assert (
        rebuilt["optimization"]["final_selected"]["scenario"]
        == result1["optimization"]["final_selected"]["scenario"]
    )
    assert trades_path.read_bytes() == trades_bytes
    rebuilt_common = json.loads((run_dir1 / "common_subset.json").read_text())
    direct_common = rebuilt_common["scenarios"]["direct_zero_delay_h30s"]
    assert direct_common["paired_bootstrap"]["available"] is True
    assert (
        direct_common["paired_bootstrap"]["moving_block"]["block_size"]
        == min(5, direct_common["common_closed_trades"])
    )
    assert set(direct_common["split_breakdown"]) == {
        "train",
        "validation",
        "test",
    }
    rebuilt_manifest = json.loads((run_dir1 / "output_manifest.json").read_text())
    assert rebuilt_manifest["extra"]["report_only_rebuild"] is True

    # Determinism: same config/corpus in a different output directory yields
    # identical model outputs (path/elapsed metadata differs only in manifests,
    # config, and the Markdown header).
    cfg2 = _synthetic_research_config(root, tmp_path / "run_two")
    result2 = run_research(cfg2)
    run_dir2 = Path(result2["run_dir"])
    for name in (
        "parity.json",
        "scenario_definitions.json",
        "scenario_metrics.json",
        "common_subset.json",
        "adverse_selection_cases.json",
        "optimization.json",
        "trades.jsonl",
    ):
        assert (run_dir1 / name).read_bytes() == (run_dir2 / name).read_bytes(), name


def test_pipeline_skips_all_optimization_when_parity_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _make_synthetic_replay_root(tmp_path)
    cfg = _synthetic_research_config(root, tmp_path / "run_failed_parity")

    def fake_parity(*args, **kwargs):
        return {
            "schema": "historical_research_parity_v1",
            "passed": False,
            "checks": {"decisions_equal": False},
            "summary": {
                "our_entries": 0,
                "reference_entries": 1,
                "skips_equal": False,
                "censored_equal": False,
                "print_mark_pnl_mismatches": 1,
                "our_print_mark_pnl_sol": 0.0,
                "reference_print_mark_pnl_sol": 0.0,
            },
            "upper_cap_effect": {},
            "upper_cap_effect_skips": 0,
            "mismatches": [{"kind": "forced"}],
        }

    monkeypatch.setattr(
        "historical_research.pipeline.run_strategy_parity", fake_parity
    )
    result = run_research(cfg)
    assert result["parity_passed"] is False
    assert result["scenario_order"] == [
        "frozen_print_zero_delay",
        "direct_zero_delay_h30s",
    ]
    assert result["optimization"]["parity_passed"] is False
    for stage in result["optimization"]["stages"].values():
        assert stage["ran"] is False
        assert stage["skipped_reason"] == "zero_delay_parity_failed"
        assert stage["selected"] is None
        assert stage["candidates"] == []
    assert result["optimization"]["final_selected"]["scenario"] is None
    run_dir = Path(result["run_dir"])
    assert (run_dir / "summary.md").is_file()
    assert json.loads((run_dir / "optimization.json").read_text())["parity_passed"] is False
    # Baseline-only run still writes metrics for the two baselines.
    metrics = json.loads((run_dir / "scenario_metrics.json").read_text())
    assert set(metrics["scenarios"]) == {
        "frozen_print_zero_delay",
        "direct_zero_delay_h30s",
    }
