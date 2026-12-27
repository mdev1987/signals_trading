#!/usr/bin/env python3
"""Stage-1 Shrine archive coverage and data-quality assessment.

Read-only, isolated historical research helper. It never edits archives,
strategy parameters, optimizer rules, paper state, or live configuration.

Modes
-----
coverage
    Summarize a saved Shrine replay index and HTTP reachability scan.
run
    Stream one or more verified Shrine hourly archives alongside same-hour
    PumpAPI archives, compute quality/reconciliation/migration metrics, and
    write JSON artifacts plus a combined summary.
"""
from __future__ import annotations

import argparse
import array
import calendar
import hashlib
import io
import json
import math
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import base58
import orjson
import zstandard

WSOL = "So11111111111111111111111111111111111111112"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
USDT = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"
USD1 = "USD1ttGY1N17NEEHLmELoaybftRBUSErhqYiQzvEmuB"
KNOWN_QUOTE_DECIMALS = {WSOL: 9, USDC: 6, USDT: 6, USD1: 6}

FROZEN = {
    "min_liquidity_sol": 30.0,
    "min_notional_sol": 0.01,
    "min_first_print_sol": 0.5,
    "max_first_print_sol": 10.0,
    "entry_deadline_ms": 150,
}

VOLATILE_KEYS = frozenset(("localTimestamp", "pub", "recv", "pubUs", "recvUs"))
TOP_ADDRESS_FIELDS = (
    "mint",
    "pool",
    "quoteMint",
    "fromPool",
    "toPool",
    "txSigner",
    "creator",
    "owner",
    "recipient",
    "mintA",
    "mintB",
)
PROGRAM_IDS = frozenset(
    (
        "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
        "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
        "11111111111111111111111111111111",
        "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL",
    )
)

# Shrine protocol -> PumpAPI venue for archive-scope trades.
PROTOCOL_TO_PA_VENUE = {
    "PUMPSWAP": "pump-amm",
    "PUMPFUN": "pump",
    "PUMPFUN_MAYHEM": "pump",
    "ORCA": "orca-whirlpool",
    "METEORA": "meteora-damm-v2",
    "METEORA_DBC": "meteora-launchpad",
    "BONK": "raydium-launchpad",
    "STONKFUN": "raydium-launchpad",
}
ARCHIVE_SCOPE_PA_TRADE_VENUES = frozenset(PROTOCOL_TO_PA_VENUE.values())
# PA venues whose trades Shrine documents as live-only / absent from the archive.
PA_LIVE_ONLY_TRADE_VENUES = frozenset(
    (
        "raydium-clmm",
        "raydium-v4",
        "raydium-cpmm",
        "meteora-dlmm",
        "meteora-dlmm-pro",
        "meteora-damm-v1",
    )
)


def hour_bounds(label: str) -> tuple[int, str]:
    """Return UTC hour start seconds and Shrine index key for YYYY-MM-DD_HH."""
    date_part, hour_part = label.split("_")
    y, mo, d = (int(x) for x in date_part.split("-"))
    hh = int(hour_part)
    start = calendar.timegm((y, mo, d, hh, 0, 0, 0, 0, 0))
    return start, f"{y:04d}/{mo:02d}/{d:02d}/{hh:02d}"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_int_raw(x: Any) -> int | None:
    if isinstance(x, bool):
        return None
    if isinstance(x, int):
        return x
    if isinstance(x, str) and x:
        try:
            if x[0] == "-":
                return -int(x[1:]) if x[1:].isdigit() else None
            return int(x) if x.isdigit() else None
        except ValueError:
            return None
    return None


def is_num(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def near_value(value: Any, raw: int | None, decimals: int | None, tol: float = 2e-6) -> bool:
    if raw is None or decimals is None or not is_num(value):
        return False
    expected = raw / (10**decimals)
    return abs(float(value) - expected) <= max(1e-9, abs(expected) * tol)


def valid_b58_bytes(value: Any, nbytes: int, cache: dict[str, bool]) -> bool:
    if not isinstance(value, str) or not value:
        return False
    hit = cache.get(value)
    if hit is not None:
        return hit
    try:
        ok = len(base58.b58decode(value)) == nbytes
    except Exception:
        ok = False
    cache[value] = ok
    return ok


def qstats(values: list[int] | array.array) -> dict[str, Any] | None:
    if not values:
        return None
    s = sorted(values)
    n = len(s)

    def q(p: float) -> int:
        return s[round((n - 1) * p)]

    return {
        "n": n,
        "min": s[0],
        "p01": q(0.01),
        "p05": q(0.05),
        "p50": q(0.50),
        "p95": q(0.95),
        "p99": q(0.99),
        "max": s[-1],
        "mean": sum(s) / n,
    }


def qfloat(values: list[float]) -> dict[str, Any] | None:
    if not values:
        return None
    s = sorted(values)
    n = len(s)

    def q(p: float) -> float:
        return s[round((n - 1) * p)]

    return {
        "n": n,
        "min": s[0],
        "p01": q(0.01),
        "p05": q(0.05),
        "p50": q(0.50),
        "p95": q(0.95),
        "p99": q(0.99),
        "max": s[-1],
        "mean": sum(s) / n,
    }


def iter_zstd_lines(path: Path) -> Iterable[str]:
    with path.open("rb") as fh:
        reader = zstandard.ZstdDecompressor().stream_reader(fh, read_across_frames=True)
        text = io.TextIOWrapper(reader, encoding="utf-8", errors="strict")
        yield from text


def canon_digest(event: dict[str, Any]) -> bytes:
    payload = orjson.dumps(
        {k: v for k, v in event.items() if k not in VOLATILE_KEYS},
        option=orjson.OPT_SORT_KEYS,
    )
    return hashlib.blake2b(payload, digest_size=16).digest()


def analyze_shrine(path: Path, hour_label: str) -> dict[str, Any]:
    """Stream one Shrine archive and return report + compact reconciliation data."""
    t_start = time.time()
    hour_start, archive_key = hour_bounds(hour_label)
    raw_size = path.stat().st_size
    sha = sha256_file(path)

    counts_proto: Counter[str] = Counter()
    counts_action: Counter[str] = Counter()
    counts_pa: Counter[str] = Counter()
    top_keys: Counter[str] = Counter()
    bd_keys: Counter[str] = Counter()
    address_stats: dict[str, Counter[str]] = defaultdict(Counter)
    addr_cache: dict[str, bool] = {}
    sig_cache: dict[str, bool] = {}
    bd_trader: Counter[str] = Counter()
    signature_stats: Counter[str] = Counter()

    ts_presence: Counter[str] = Counter()
    ts_non_numeric: Counter[str] = Counter()
    ts_min: dict[str, int | float] = {}
    ts_max: dict[str, int | float] = {}
    local_outside_hour = 0
    chain_containment: Counter[str] = Counter()
    local_chain = array.array("q")
    local_pub = array.array("q")
    pub_recv = array.array("q")
    local_recv = array.array("q")
    pubus_mod = array.array("q")
    recvus_mod = array.array("q")
    pubus_minus = array.array("q")
    recvus_minus = array.array("q")
    negative_local_chain = 0
    neg_lc_examples: list[dict[str, Any]] = []
    micro_checks: Counter[str] = Counter()

    ordering: Counter[str] = Counter()
    prev_local: int | None = None
    prev_key: tuple[int, int] | None = None
    max_block_back = 0
    max_local_back = 0
    order_examples: list[dict[str, Any]] = []

    sig_pos: dict[str, int] = {}
    sig_conflicts: dict[str, set[tuple[int, int]]] = {}
    sig_conflict_event_count = 0

    canon_seen: dict[bytes, int] = {}
    dup_groups: dict[bytes, list[Any]] = {}
    raw_seen: set[bytes] = set()
    raw_dup_by_pa: Counter[str] = Counter()
    raw_dup_total = 0
    canonical_dup_extra_by_pa: Counter[str] = Counter()
    line_blocks = array.array("i")
    line_is_dup = bytearray(b"\x00")

    key_seen: dict[bytes, bytes] = {}
    key_diff_by_pa: Counter[str] = Counter()
    key_diff_examples: list[dict[str, Any]] = []
    swap_key_seen: dict[bytes, int] = {}
    swap_key_dup_groups = 0
    swap_key_dup_rows = 0
    swap_dup_blocks: list[int] = []

    breakdown_len_hist: Counter[int] = Counter()
    bd_total = 0
    bd_missing_ix = 0
    bd_missing_inner = 0
    bd_ix_presence_by_protocol: dict[str, Counter[str]] = defaultdict(Counter)
    bd_action_mismatch_events = 0
    bd_mixed_side_events = 0
    bd_out_of_order_events = 0
    multi_bd_by_pa: Counter[str] = Counter()
    bd_raw_both = 0
    bd_raw_bad = 0
    bd_bad_by_pa: Counter[str] = Counter()
    bd_reserve_pair_present = 0
    bd_reserve_pair_positive = 0
    bd_vq_present = 0
    bd_vt_present = 0
    bd_both_virtual = 0
    bd_neither_virtual = 0
    bd_user_quote_present = 0
    bd_user_token_present = 0
    bd_fees_present = 0
    bd_token_fees_present = 0

    trade_total = 0
    trade_raw_bad_or_missing = 0
    trade_raw_nonpositive_by_pa: Counter[str] = Counter()
    trade_single_bd_checked = 0
    trade_single_bd_equal_raw = 0
    float_raw_quote_checked = 0
    float_raw_quote_mismatch = 0
    float_raw_quote_max_diff = 0.0
    multi_relation: Counter[str] = Counter()
    multi_relation_examples: list[dict[str, Any]] = []

    reserve_event_presence: dict[str, Counter[str]] = defaultdict(Counter)
    ps = Counter()
    ps_quote_mints: Counter[str] = Counter()
    ps_quote_non_wsol: Counter[str] = Counter()
    ps_breakdown_len_hist: Counter[int] = Counter()
    ps_virtual_event: Counter[str] = Counter()
    ps_virtual_bd: Counter[str] = Counter()
    ps_vq_parse: Counter[str] = Counter()
    ps_vt_parse: Counter[str] = Counter()
    ps_bd_vq_parse: Counter[str] = Counter()
    ps_bd_vt_parse: Counter[str] = Counter()
    ps_event_eq_first_bd_res = 0
    ps_all_bd_reserves_positive = 0
    ps_event_vs_first_vq: Counter[str] = Counter()
    ps_event_vs_first_vt: Counter[str] = Counter()
    ps_float_reserve_checked = 0
    ps_float_reserve_mismatch = 0
    ps_float_reserve_max_diff = 0.0
    ps_token_decimal_hist: Counter[Any] = Counter()
    ps_vq_scale_ok = 0
    ps_vq_scale_bad = 0
    ps_vt_scale_ok = 0
    ps_vt_scale_bad = 0
    ps_orient: Counter[str] = Counter()
    ps_quote_ge_30sol = 0
    ps_wsol_quote_ge_30sol = 0

    migrations: list[dict[str, Any]] = []
    migration_field_presence: dict[str, Counter[str]] = defaultdict(Counter)
    migrate_by_protocol: Counter[str] = Counter()
    migrate_to_protocol: Counter[str] = Counter()
    migrate_pairs: Counter[str] = Counter()
    create_pools: list[dict[str, Any]] = []
    ps_buys_by_pool: dict[str, list[tuple[Any, ...]]] = defaultdict(list)

    trade_rows: list[tuple[Any, ...]] = []
    trade_sig_set: set[str] = set()
    raw_trade_rows = 0

    lines = 0
    nonempty_lines = 0
    malformed = 0
    decompressed_bytes = 0

    with path.open("rb") as fh:
        zr = zstandard.ZstdDecompressor().stream_reader(fh, read_across_frames=True)
        text = io.TextIOWrapper(zr, encoding="utf-8", errors="strict")
        for line_no, line in enumerate(text, 1):
            lines += 1
            line_bytes = line.encode("utf-8")
            decompressed_bytes += len(line_bytes)
            stripped = line.strip()
            if not stripped:
                line_blocks.append(0)
                line_is_dup.append(0)
                continue
            nonempty_lines += 1
            try:
                e = orjson.loads(stripped)
            except Exception:
                malformed += 1
                line_blocks.append(0)
                line_is_dup.append(0)
                continue
            if not isinstance(e, dict):
                malformed += 1
                line_blocks.append(0)
                line_is_dup.append(0)
                continue

            action = e.get("action")
            protocol = e.get("protocol")
            pa_key = f"{protocol}:{action}"
            counts_action[str(action)] += 1
            counts_proto[str(protocol)] += 1
            counts_pa[pa_key] += 1
            for k in e:
                top_keys[k] += 1
            block = e.get("block") if isinstance(e.get("block"), int) else None
            txidx = e.get("txIndex") if isinstance(e.get("txIndex"), int) else None
            sig = e.get("signature")
            local = e.get("localTimestamp") if isinstance(e.get("localTimestamp"), int) else None
            line_blocks.append(block if block is not None else 0)

            # canonical duplicates and exact raw duplicate lines
            cdig = canon_digest(e)
            cid = canon_seen.get(cdig)
            if cid is None:
                canon_seen[cdig] = line_no
                line_is_dup.append(0)
            else:
                line_is_dup.append(1)
                raw = stripped.encode("utf-8")
                rh = hashlib.blake2b(raw, digest_size=16).digest()
                if rh in raw_seen:
                    raw_dup_total += 1
                    raw_dup_by_pa[pa_key] += 1
                else:
                    raw_seen.add(rh)
                canonical_dup_extra_by_pa[pa_key] += 1
                g = dup_groups.get(cdig)
                if g is None:
                    dup_groups[cdig] = [
                        cid,
                        line_no,
                        2,
                        protocol,
                        action,
                        block,
                        txidx,
                    ]
                else:
                    g[1] = line_no
                    g[2] += 1
            # raw seen is needed for exact duplicates even when first seen
            if cid is None:
                rh = hashlib.blake2b(stripped.encode("utf-8"), digest_size=16).digest()
                raw_seen.add(rh)

            # same identity key with differing canonical payload
            if sig is not None and block is not None and txidx is not None:
                identity = (
                    f"{protocol}|{action}|{sig}|{block}|{txidx}|{e.get('pool')}|{e.get('mint')}"
                )
                kh = hashlib.blake2b(identity.encode("utf-8"), digest_size=16).digest()
                prev_cd = key_seen.get(kh)
                if prev_cd is None:
                    key_seen[kh] = cdig
                elif prev_cd != cdig:
                    key_diff_by_pa[pa_key] += 1
                    if len(key_diff_examples) < 5:
                        key_diff_examples.append(
                            {
                                "line": line_no,
                                "protocol": protocol,
                                "action": action,
                                "signature": sig,
                                "block": block,
                                "txIndex": txidx,
                                "pool": e.get("pool"),
                                "mint": e.get("mint"),
                            }
                        )

            # addresses and signatures (base58 decode, not regex)
            for fld in TOP_ADDRESS_FIELDS:
                if fld in e:
                    val = e[fld]
                    st = address_stats[fld]
                    if val is None or val == "":
                        st["missing_or_empty"] += 1
                    else:
                        st["present"] += 1
                        if valid_b58_bytes(val, 32, addr_cache):
                            st["valid_32_bytes"] += 1
                        else:
                            st["invalid"] += 1
            if sig is None or sig == "":
                signature_stats["missing_or_empty"] += 1
            else:
                signature_stats["present"] += 1
                if valid_b58_bytes(sig, 64, sig_cache):
                    signature_stats["valid_64_bytes"] += 1
                else:
                    signature_stats["invalid"] += 1

            # timestamps
            for fld in ("timestamp", "localTimestamp", "pub", "recv", "pubUs", "recvUs"):
                if fld in e:
                    val = e[fld]
                    ts_presence[fld] += 1
                    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
                        ts_non_numeric[fld] += 1
                    else:
                        iv = int(val)
                        if fld not in ts_min or iv < ts_min[fld]:
                            ts_min[fld] = iv
                        if fld not in ts_max or iv > ts_max[fld]:
                            ts_max[fld] = iv
            ts = e.get("timestamp") if isinstance(e.get("timestamp"), int) else None
            pub = e.get("pub") if isinstance(e.get("pub"), int) else None
            recv = e.get("recv") if isinstance(e.get("recv"), int) else None
            pub_us = e.get("pubUs") if isinstance(e.get("pubUs"), int) else None
            recv_us = e.get("recvUs") if isinstance(e.get("recvUs"), int) else None
            if local is not None:
                if not (hour_start * 1000 <= local < (hour_start + 3600) * 1000):
                    local_outside_hour += 1
            if ts is not None:
                if ts < hour_start:
                    chain_containment["before"] += 1
                elif ts >= hour_start + 3600:
                    chain_containment["after"] += 1
                else:
                    chain_containment["within"] += 1
            if ts is not None and local is not None:
                d = local - ts * 1000
                local_chain.append(d)
                if d < 0:
                    negative_local_chain += 1
                    if len(neg_lc_examples) < 3:
                        neg_lc_examples.append(
                            {
                                "line": line_no,
                                "timestamp": ts,
                                "localTimestamp": local,
                                "delta_ms": d,
                                "protocol": protocol,
                                "action": action,
                            }
                        )
            if local is not None and pub is not None:
                local_pub.append(local - pub)
            if pub is not None and recv is not None:
                pub_recv.append(pub - recv)
            if local is not None and recv is not None:
                local_recv.append(local - recv)
            if pub_us is not None:
                pubus_mod.append(pub_us % 1000)
                if pub is not None:
                    pubus_minus.append(pub_us - pub * 1000)
                    micro_checks["pubUs_present"] += 1
                    if pub_us // 1000 == pub:
                        micro_checks["pubUs_floor_matches_pub"] += 1
                    if 0 <= pub_us - pub * 1000 < 1000:
                        micro_checks["pubUs_in_ms"] += 1
            if recv_us is not None:
                recvus_mod.append(recv_us % 1000)
                if recv is not None:
                    recvus_minus.append(recv_us - recv * 1000)
                    micro_checks["recvUs_present"] += 1
                    if recv_us // 1000 == recv:
                        micro_checks["recvUs_floor_matches_recv"] += 1
                    if 0 <= recv_us - recv * 1000 < 1000:
                        micro_checks["recvUs_in_ms"] += 1

            # ordering in observed stream
            if prev_local is not None and local is not None and local < prev_local:
                ordering["local_ms_adjacent_decrease"] += 1
                if prev_local - local > max_local_back:
                    max_local_back = prev_local - local
            if local is not None:
                prev_local = local
            if block is not None and txidx is not None:
                key = (block, txidx)
                if prev_key is not None:
                    if block < prev_key[0]:
                        ordering["block_adjacent_decrease"] += 1
                        if prev_key[0] - block > max_block_back:
                            max_block_back = prev_key[0] - block
                        if len(order_examples) < 5:
                            order_examples.append(
                                {"line": line_no, "prev": prev_key, "cur": key, "kind": "block"}
                            )
                    elif block == prev_key[0]:
                        if txidx < prev_key[1]:
                            ordering["same_block_tx_adjacent_decrease"] += 1
                        elif txidx == prev_key[1]:
                            ordering["same_block_tx_repeat"] += 1
                        else:
                            ordering["same_block_tx_increase"] += 1
                    else:
                        ordering["block_adjacent_increase"] += 1
                prev_key = key

            # signature identity / reorg detection
            if isinstance(sig, str) and sig:
                pos = ((block if block is not None else -1) << 20) | (txidx if txidx is not None else -1)
                prev_pos = sig_pos.get(sig)
                if prev_pos is None:
                    sig_pos[sig] = pos
                else:
                    if prev_pos != pos:
                        s = sig_conflicts.get(sig)
                        if s is None:
                            sig_conflict_event_count += 2
                            s = set()
                            sig_conflicts[sig] = s
                        else:
                            sig_conflict_event_count += 1
                        s.add((prev_pos >> 20, prev_pos & 0xFFFFF))
                        s.add((block if block is not None else -1, txidx if txidx is not None else -1))
                    else:
                        if sig in sig_conflicts:
                            sig_conflict_event_count += 1
            else:
                signature_stats["missing_or_empty"] += 1

            bd = e.get("breakdown")
            bd_len = len(bd) if isinstance(bd, list) else 0
            if isinstance(bd, list):
                breakdown_len_hist[bd_len] += 1
            if bd_len > 1:
                multi_bd_by_pa[pa_key] += 1
            compact_bd: list[tuple[Any, ...]] = []
            if isinstance(bd, list):
                bd_total += len(bd)
                actions_in_bd: set[str] = set()
                prev_ix: tuple[int, int] | None = None
                bd_ix_ok = True
                for b in bd:
                    if not isinstance(b, dict):
                        continue
                    for bk in b:
                        bd_keys[bk] += 1
                    b_action = b.get("action")
                    if isinstance(b_action, str):
                        actions_in_bd.add(b_action)
                    ix = b.get("ixIndex")
                    inner = b.get("innerIndex")
                    if isinstance(ix, int):
                        bd_ix_presence_by_protocol[str(protocol)]["ix"] += 1
                    else:
                        bd_missing_ix += 1
                    if isinstance(inner, int):
                        bd_ix_presence_by_protocol[str(protocol)]["inner"] += 1
                    else:
                        bd_missing_inner += 1
                    if isinstance(ix, int) and isinstance(inner, int):
                        cur_ix = (ix, inner)
                        if prev_ix is not None and cur_ix < prev_ix:
                            bd_ix_ok = False
                        prev_ix = cur_ix
                    trader = b.get("trader")
                    if isinstance(trader, str):
                        if trader == "":
                            bd_trader["empty"] += 1
                        elif valid_b58_bytes(trader, 32, addr_cache):
                            bd_trader["valid_32_bytes"] += 1
                        else:
                            bd_trader["invalid"] += 1
                    else:
                        bd_trader["missing"] += 1
                    tr = parse_int_raw(b.get("tokenAmountRaw"))
                    qr = parse_int_raw(b.get("quoteAmountRaw"))
                    if tr is not None and tr > 0 and qr is not None and qr > 0:
                        bd_raw_both += 1
                    else:
                        bd_raw_bad += 1
                        bd_bad_by_pa[pa_key] += 1
                    tpool = parse_int_raw(b.get("tokensInPoolRaw"))
                    qpool = parse_int_raw(b.get("quoteInPoolRaw"))
                    if tpool is not None and qpool is not None:
                        bd_reserve_pair_present += 1
                        if tpool > 0 and qpool > 0:
                            bd_reserve_pair_positive += 1
                    vq = b.get("virtualQuoteReservesRaw")
                    vt = b.get("virtualTokenReservesRaw")
                    ivq = parse_int_raw(vq)
                    ivt = parse_int_raw(vt)
                    if vq is not None or "virtualQuoteReserves" in b:
                        bd_vq_present += 1
                        ps_bd_vq_parse["negative" if ivq is not None and ivq < 0 else ("zero" if ivq == 0 else ("positive" if ivq is not None else "missing_raw"))] += 1
                    if vt is not None or "virtualTokenReserves" in b:
                        bd_vt_present += 1
                        ps_bd_vt_parse["negative" if ivt is not None and ivt < 0 else ("zero" if ivt == 0 else ("positive" if ivt is not None else "missing_raw"))] += 1
                    if vq is not None and vt is not None:
                        bd_both_virtual += 1
                    if vq is None and vt is None:
                        bd_neither_virtual += 1
                    if "userQuoteAmount" in b or "userQuoteAmountRaw" in b:
                        bd_user_quote_present += 1
                    if "userTokenAmount" in b or "userTokenAmountRaw" in b:
                        bd_user_token_present += 1
                    if "fees" in b:
                        bd_fees_present += 1
                    if "tokenFees" in b:
                        bd_token_fees_present += 1
                    if action in ("buy", "sell"):
                        compact_bd.append(
                            (
                                b_action,
                                ix,
                                inner,
                                trader,
                                b.get("quoteAmount"),
                                b.get("tokenAmount"),
                                qr,
                                tr,
                                b.get("userQuoteAmount"),
                                b.get("userTokenAmount"),
                                parse_int_raw(b.get("userQuoteAmountRaw")),
                                parse_int_raw(b.get("userTokenAmountRaw")),
                                qpool,
                                tpool,
                                ivq,
                                ivt,
                            )
                        )
                if actions_in_bd and ("buy" in actions_in_bd and "sell" in actions_in_bd):
                    bd_mixed_side_events += 1
                if any(isinstance(b, dict) and b.get("action") != action for b in bd):
                    bd_action_mismatch_events += 1
                if not bd_ix_ok:
                    bd_out_of_order_events += 1

            # trade-level work
            if action in ("buy", "sell"):
                raw_trade_rows += 1
                trade_total += 1
                tr = parse_int_raw(e.get("tokenAmountRaw"))
                qr = parse_int_raw(e.get("quoteAmountRaw"))
                if tr is None or qr is None or tr <= 0 or qr <= 0:
                    trade_raw_bad_or_missing += 1
                    trade_raw_nonpositive_by_pa[pa_key] += 1
                if isinstance(bd, list) and len(bd) == 1 and isinstance(bd[0], dict):
                    trade_single_bd_checked += 1
                    if (
                        tr is not None
                        and qr is not None
                        and parse_int_raw(bd[0].get("tokenAmountRaw")) == tr
                        and parse_int_raw(bd[0].get("quoteAmountRaw")) == qr
                    ):
                        trade_single_bd_equal_raw += 1
                if e.get("quoteMint") == WSOL and qr is not None and is_num(e.get("quoteAmount")):
                    float_raw_quote_checked += 1
                    expected = qr / 1e9
                    diff = abs(expected - float(e["quoteAmount"]))
                    if diff > max(1e-12, abs(expected) * 1e-9):
                        float_raw_quote_mismatch += 1
                    if diff > float_raw_quote_max_diff:
                        float_raw_quote_max_diff = diff
                if isinstance(bd, list) and len(bd) > 1:
                    sq = st = 0
                    ok = True
                    for b in bd:
                        if not isinstance(b, dict):
                            ok = False
                            break
                        bq = parse_int_raw(b.get("quoteAmountRaw"))
                        bt = parse_int_raw(b.get("tokenAmountRaw"))
                        ba = b.get("action")
                        if bq is None or bt is None or ba not in ("buy", "sell"):
                            ok = False
                            break
                        sgn = 1 if ba == "buy" else -1
                        sq += sgn * bq
                        st += sgn * bt
                    if ok and tr is not None and qr is not None:
                        net_ok = tr == abs(st) and qr == abs(sq)
                        if net_ok:
                            multi_relation["top_raw_equals_abs_signed_net"] += 1
                            if st == 0:
                                multi_relation["net_token_zero"] += 1
                            action_matches_token_net = (
                                (action == "buy" and st > 0) or (action == "sell" and st < 0)
                            )
                            if action_matches_token_net:
                                multi_relation["action_matches_net_token_sign"] += 1
                            else:
                                multi_relation["action_not_net_token_sign"] += 1
                                if len(multi_relation_examples) < 3:
                                    multi_relation_examples.append(
                                        {
                                            "line": line_no,
                                            "protocol": protocol,
                                            "action": action,
                                            "tokenAmountRaw": tr,
                                            "quoteAmountRaw": qr,
                                            "netToken": st,
                                            "netQuote": sq,
                                        }
                                    )
                        else:
                            multi_relation["top_ne_signed_net"] += 1
                    else:
                        multi_relation["unparsed_breakdown"] += 1

                rp = reserve_event_presence[str(protocol)]
                tpool = parse_int_raw(e.get("tokensInPoolRaw"))
                qpool = parse_int_raw(e.get("quoteInPoolRaw"))
                if tpool is not None and qpool is not None:
                    rp["raw_pair_present"] += 1
                    if tpool > 0 and qpool > 0:
                        rp["raw_pair_positive"] += 1
                else:
                    rp["raw_pair_missing"] += 1
                if "tokensInPool" in e and is_num(e.get("tokensInPool")):
                    rp["float_token_present"] += 1
                if "quoteInPool" in e and is_num(e.get("quoteInPool")):
                    rp["float_quote_present"] += 1

                if protocol == "PUMPSWAP":
                    ps[action] += 1
                    ps_breakdown_len_hist[bd_len] += 1
                    qm = e.get("quoteMint")
                    if qm == WSOL:
                        ps_quote_mints["WSOL"] += 1
                    elif qm is None or qm == "":
                        ps_quote_mints["missing"] += 1
                    else:
                        ps_quote_mints["other"] += 1
                        ps_quote_non_wsol[str(qm)] += 1
                    vq_present = "virtualQuoteReservesRaw" in e or "virtualQuoteReserves" in e
                    vt_present = "virtualTokenReservesRaw" in e or "virtualTokenReserves" in e
                    ps_orient[
                        f"{'WSOL' if qm == WSOL else 'other'}:"
                        f"{'both' if vq_present and vt_present else 'vq' if vq_present else 'vt' if vt_present else 'none'}"
                    ] += 1
                    if vq_present and vt_present:
                        ps_virtual_event["both"] += 1
                    elif vq_present:
                        ps_virtual_event["only_virtualQuoteReserves"] += 1
                    elif vt_present:
                        ps_virtual_event["only_virtualTokenReserves"] += 1
                    else:
                        ps_virtual_event["neither"] += 1
                    ev_pair = tpool is not None and qpool is not None and tpool > 0 and qpool > 0
                    if ev_pair:
                        ps["event_reserve_pair_positive"] += 1
                        if qpool >= int(FROZEN["min_liquidity_sol"] * 1e9):
                            ps_quote_ge_30sol += 1
                            if qm == WSOL:
                                ps_wsol_quote_ge_30sol += 1
                    else:
                        ps["event_reserve_pair_missing_or_bad"] += 1
                    if isinstance(bd, list) and bd:
                        b0 = bd[0] if isinstance(bd[0], dict) else {}
                        t0 = parse_int_raw(b0.get("tokensInPoolRaw"))
                        q0 = parse_int_raw(b0.get("quoteInPoolRaw"))
                        if ev_pair and t0 is not None and q0 is not None and tpool == t0 and qpool == q0:
                            ps_event_eq_first_bd_res += 1
                        all_ok = True
                        for b in bd:
                            if not isinstance(b, dict):
                                all_ok = False
                                continue
                            tb = parse_int_raw(b.get("tokensInPoolRaw"))
                            qb = parse_int_raw(b.get("quoteInPoolRaw"))
                            if tb is None or qb is None or tb <= 0 or qb <= 0:
                                all_ok = False
                        if all_ok:
                            ps_all_bd_reserves_positive += 1
                        for vf, counter in (
                            ("virtualQuoteReservesRaw", ps_event_vs_first_vq),
                            ("virtualTokenReservesRaw", ps_event_vs_first_vt),
                        ):
                            evv = parse_int_raw(e.get(vf)) if vf in e else None
                            bdv = parse_int_raw(b0.get(vf)) if vf in b0 else None
                            if evv is not None and bdv is not None:
                                counter["both_present"] += 1
                                counter["equal" if evv == bdv else "differ"] += 1
                        ivq = parse_int_raw(e.get("virtualQuoteReservesRaw"))
                        if "virtualQuoteReserves" in e or "virtualQuoteReservesRaw" in e:
                            if ivq is None:
                                ps_vq_parse["missing_raw"] += 1
                            else:
                                ps_vq_parse["negative" if ivq < 0 else ("zero" if ivq == 0 else "positive")] += 1
                        ivt = parse_int_raw(e.get("virtualTokenReservesRaw"))
                        if "virtualTokenReserves" in e or "virtualTokenReservesRaw" in e:
                            if ivt is None:
                                ps_vt_parse["missing_raw"] += 1
                            else:
                                ps_vt_parse["negative" if ivt < 0 else ("zero" if ivt == 0 else "positive")] += 1
                        for b in bd:
                            if not isinstance(b, dict):
                                continue
                            bvq = "virtualQuoteReservesRaw" in b or "virtualQuoteReserves" in b
                            bvt = "virtualTokenReservesRaw" in b or "virtualTokenReserves" in b
                            if bvq and bvt:
                                ps_virtual_bd["both"] += 1
                            elif bvq:
                                ps_virtual_bd["only_virtualQuoteReserves"] += 1
                            elif bvt:
                                ps_virtual_bd["only_virtualTokenReserves"] += 1
                            else:
                                ps_virtual_bd["neither"] += 1
                    if qm == WSOL and qpool is not None and is_num(e.get("quoteInPool")):
                        ps_float_reserve_checked += 1
                        expected = qpool / 1e9
                        diff = abs(expected - float(e["quoteInPool"]))
                        if diff > max(1e-12, abs(expected) * 1e-9):
                            ps_float_reserve_mismatch += 1
                        if diff > ps_float_reserve_max_diff:
                            ps_float_reserve_max_diff = diff
                    # infer token decimals from tokensInPool float/raw and check virtual scaling
                    tokdec: int | None = None
                    tf = e.get("tokensInPool")
                    if tpool is not None and tpool > 0 and is_num(tf) and tf > 0:
                        for d in range(0, 13):
                            if abs(float(tf) * (10**d) - tpool) <= max(1.0, abs(tpool) * 1e-12):
                                tokdec = d
                                break
                    if qm == WSOL:
                        ps_token_decimal_hist[tokdec if tokdec is not None else "no_pow10"] += 1
                        if vq_present and not vt_present:
                            vqraw = parse_int_raw(e.get("virtualQuoteReservesRaw"))
                            vqf = e.get("virtualQuoteReserves")
                            if vqraw is not None and is_num(vqf):
                                if abs(float(vqf) * 1e9 - vqraw) <= 1:
                                    ps_vq_scale_ok += 1
                                else:
                                    ps_vq_scale_bad += 1
                        if vt_present and not vq_present:
                            vtraw = parse_int_raw(e.get("virtualTokenReservesRaw"))
                            vtf = e.get("virtualTokenReserves")
                            if vtraw is not None and is_num(vtf) and tokdec is not None:
                                if abs(float(vtf) * (10**tokdec) - vtraw) <= 1:
                                    ps_vt_scale_ok += 1
                                else:
                                    ps_vt_scale_bad += 1
                    # swap-key duplicate detection
                    if isinstance(bd, list):
                        for b in bd:
                            if not isinstance(b, dict):
                                continue
                            ix = b.get("ixIndex")
                            inner = b.get("innerIndex")
                            if (
                                isinstance(ix, int)
                                and isinstance(inner, int)
                                and block is not None
                                and txidx is not None
                                and isinstance(e.get("pool"), str)
                            ):
                                sk = f"{block}|{txidx}|{e.get('pool')}|{ix}|{inner}".encode()
                                skh = hashlib.blake2b(sk, digest_size=16).digest()
                                prev = swap_key_seen.get(skh)
                                if prev is None:
                                    swap_key_seen[skh] = line_no
                                else:
                                    swap_key_dup_groups += 1
                                    swap_key_dup_rows += 1
                                    if len(swap_dup_blocks) < 3:
                                        swap_dup_blocks.append(block)
                    if action == "buy" and qm == WSOL and isinstance(e.get("pool"), str):
                        ps_buys_by_pool[e["pool"]].append(
                            (
                                line_no,
                                sig,
                                block,
                                txidx,
                                ts,
                                local,
                                e.get("mint"),
                                qm,
                                qr,
                                tr,
                                tpool,
                                qpool,
                                e.get("quoteAmount"),
                                e.get("tokenAmount"),
                                bd_len,
                            )
                        )

                trade_sig_set.add(str(sig))
                if cid is None:
                    trade_rows.append(
                        (
                            line_no,
                            str(protocol),
                            str(action),
                            str(sig),
                            block,
                            txidx,
                            e.get("pool"),
                            e.get("mint"),
                            e.get("quoteMint"),
                            e.get("quoteAmount"),
                            e.get("tokenAmount"),
                            qr,
                            tr,
                            local,
                            ts,
                            bd_len,
                            tuple(compact_bd),
                        )
                    )

            if action == "migrate":
                mp = str(protocol)
                mtp = str(e.get("toProtocol"))
                migrate_by_protocol[mp] += 1
                migrate_to_protocol[mtp] += 1
                migrate_pairs[f"{mp}->{mtp}"] += 1
                for fld in (
                    "signature",
                    "block",
                    "txIndex",
                    "timestamp",
                    "localTimestamp",
                    "mint",
                    "fromPool",
                    "toPool",
                    "toProtocol",
                    "quoteMint",
                    "quoteInPool",
                    "quoteInPoolRaw",
                    "pool",
                    "quoteAmount",
                    "quoteAmountRaw",
                    "tokenAmount",
                    "tokenAmountRaw",
                    "launchpad",
                    "pub",
                    "recv",
                    "pubUs",
                    "recvUs",
                ):
                    st = migration_field_presence[fld]
                    if fld in e and e[fld] is not None:
                        st["present"] += 1
                        if fld in ("mint", "fromPool", "toPool"):
                            if valid_b58_bytes(e[fld], 32, addr_cache):
                                st["valid_32_bytes"] += 1
                            else:
                                st["invalid"] += 1
                    else:
                        st["missing"] += 1
                migrations.append(
                    {
                        "line": line_no,
                        "signature": sig,
                        "block": block,
                        "txIndex": txidx,
                        "timestamp": ts,
                        "localTimestamp": local,
                        "mint": e.get("mint"),
                        "fromPool": e.get("fromPool"),
                        "toPool": e.get("toPool"),
                        "toProtocol": e.get("toProtocol"),
                        "protocol": protocol,
                        "quoteMint": e.get("quoteMint"),
                        "quoteInPool": e.get("quoteInPool"),
                        "quoteAmount": e.get("quoteAmount"),
                        "tokenAmount": e.get("tokenAmount"),
                    }
                )

            if action == "createPool":
                create_pools.append(
                    {
                        "line": line_no,
                        "signature": sig,
                        "block": block,
                        "txIndex": txidx,
                        "timestamp": ts,
                        "localTimestamp": local,
                        "protocol": protocol,
                        "pool": e.get("pool"),
                        "mint": e.get("mint"),
                        "quoteMint": e.get("quoteMint"),
                        "quoteInPool": e.get("quoteInPool"),
                        "quoteInPoolRaw": e.get("quoteInPoolRaw"),
                        "tokensInPool": e.get("tokensInPool"),
                        "tokensInPoolRaw": e.get("tokensInPoolRaw"),
                        "creator": e.get("creator"),
                    }
                )

    parse_seconds = time.time() - t_start

    # duplicate span classification and burst statistics
    near_groups = 0
    far_groups = 0
    near_extra = 0
    far_extra = 0
    far_min_line = None
    far_max_line = None
    far_size_hist: Counter[int] = Counter()
    for g in dup_groups.values():
        first_line, last_line, count = g[0], g[1], g[2]
        span = last_line - first_line
        if span < 100:
            near_groups += 1
            near_extra += count - 1
        else:
            far_groups += 1
            far_extra += count - 1
            far_size_hist[count] += 1
            if far_min_line is None or first_line < far_min_line:
                far_min_line = first_line
            if far_max_line is None or last_line > far_max_line:
                far_max_line = last_line
    burst_stats: dict[str, Any] | None = None
    if far_min_line is not None and far_max_line is not None:
        extra = 0
        blocks_in_burst: set[int] = set()
        for ln in range(far_min_line, far_max_line + 1):
            if ln < len(line_is_dup) and line_is_dup[ln]:
                extra += 1
            b = line_blocks[ln] if ln < len(line_blocks) else 0
            if b:
                blocks_in_burst.add(b)
        total_lines = far_max_line - far_min_line + 1
        burst_stats = {
            "line_start": far_min_line,
            "line_end": far_max_line,
            "lines_in_span": total_lines,
            "canonical_duplicate_extra_rows": extra,
            "unique_or_first_events": total_lines - extra,
            "distinct_blocks": len(blocks_in_burst),
            "block_min": min(blocks_in_burst) if blocks_in_burst else None,
            "block_max": max(blocks_in_burst) if blocks_in_burst else None,
            "far_group_sizes": {str(k): v for k, v in sorted(far_size_hist.items())},
        }

    # same-signature reorg details
    reorg_examples = []
    for s, positions in list(sig_conflicts.items())[:5]:
        items = []
        for block, tx in sorted(positions):
            items.append({"block": block, "txIndex": tx})
        reorg_examples.append({"signature": s, "positions": items})

    # migration analysis (PumpSwap destination)
    mig_ps = [
        m
        for m in migrations
        if m.get("protocol") == "PUMPFUN" and m.get("toProtocol") == "PUMPSWAP"
    ]
    cp_index: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for cp in create_pools:
        cp_index[(cp["signature"], cp["block"], cp["txIndex"], cp["pool"])].append(cp)
    mig_summary: Counter[str] = Counter()
    deltas_first_any: list[int] = []
    deltas_first_qual: list[int] = []
    first_size_sol: list[float] = []
    first_reserve_sol: list[float] = []
    mig_examples: list[dict[str, Any]] = []
    for m in mig_ps:
        matches = cp_index.get((m["signature"], m["block"], m["txIndex"], m["toPool"]), [])
        mig_summary[f"createPool_match_{len(matches)}"] += 1
        if len(matches) != 1:
            continue
        cp = matches[0]
        mig_summary[
            "createPool_same_sig_block_tx_pool_mint"
            if cp.get("mint") == m.get("mint")
            else "createPool_mint_mismatch"
        ] += 1
        cp_qm = cp.get("quoteMint")
        cp_q_raw = parse_int_raw(cp.get("quoteInPoolRaw"))
        ws = cp_qm == WSOL
        liq_ok = bool(cp_q_raw is not None and cp_q_raw >= int(FROZEN["min_liquidity_sol"] * 1e9))
        if ws:
            mig_summary["gate_wsol"] += 1
        else:
            mig_summary["gate_non_wsol"] += 1
        if liq_ok:
            mig_summary["createPool_opening_quote_ge_30sol"] += 1
        gate = ws and liq_ok
        if gate:
            mig_summary["gate_eligible_migrations"] += 1
        if isinstance(m.get("quoteAmount"), (int, float)) and isinstance(cp.get("quoteInPool"), (int, float)):
            mig_summary[
                "migrate_quoteAmount_eq_createPool_quoteInPool"
                if float(m["quoteAmount"]) == float(cp["quoteInPool"])
                else "migrate_quoteAmount_differs_createPool_quoteInPool"
            ] += 1
        all_buys = ps_buys_by_pool.get(m["toPool"], [])
        same_mint = [b for b in all_buys if b[6] == m["mint"]]
        post_wsol = [b for b in same_mint if b[0] > m["line"] and b[7] == WSOL]
        pre_wsol = [b for b in same_mint if b[0] < m["line"] and b[7] == WSOL]
        if post_wsol:
            mig_summary["post_line_wsol_buys_present"] += 1
        else:
            mig_summary["post_line_wsol_buys_none"] += 1
        if pre_wsol:
            mig_summary["pre_line_wsol_buys_present"] += 1
            if any(b[1] == m["signature"] for b in pre_wsol):
                mig_summary["same_tx_buy_before_migration_line"] += 1
        naive_any = [
            b
            for b in same_mint
            if b[7] == WSOL
            and isinstance(b[5], int)
            and isinstance(m["localTimestamp"], int)
            and b[5] >= m["localTimestamp"]
        ]
        naive_first = sorted(naive_any, key=lambda b: (b[5], b[0]))[:1]
        post_by_time = sorted(post_wsol, key=lambda b: (b[5] if isinstance(b[5], int) else 10**30, b[0]))[:1]
        if naive_first and post_by_time and naive_first[0][0] < m["line"] < post_by_time[0][0]:
            mig_summary["naive_time_pick_preline_instead_of_postline"] += 1
        first_any = post_by_time[0] if post_by_time else None
        if first_any and isinstance(first_any[5], int) and isinstance(m["localTimestamp"], int):
            deltas_first_any.append(first_any[5] - m["localTimestamp"])
        qual = [
            b
            for b in post_wsol
            if parse_int_raw(b[8]) is not None
            and parse_int_raw(b[8]) >= int(FROZEN["min_notional_sol"] * 1e9)
        ]
        firstq = min(qual, key=lambda b: (b[5] if isinstance(b[5], int) else 10**30, b[0])) if qual else None
        # distinguish stream-line order vs localTimestamp order among post-line qualifying buys
        if qual:
            by_line = min(qual, key=lambda b: b[0])
            if firstq is not None and by_line[0] != firstq[0]:
                mig_summary["postline_first_qual_line_order_differs_from_time_order"] += 1
        if gate:
            if post_wsol:
                mig_summary["gate_has_post_buy"] += 1
            if qual:
                mig_summary["gate_has_qual_buy"] += 1
                b = firstq
                assert b is not None
                loc_delta = (
                    b[5] - m["localTimestamp"]
                    if isinstance(b[5], int) and isinstance(m["localTimestamp"], int)
                    else None
                )
                sec_delta = (
                    (b[4] - m["timestamp"]) * 1000
                    if isinstance(b[4], int) and isinstance(m["timestamp"], int)
                    else None
                )
                qraw = parse_int_raw(b[8])
                assert qraw is not None
                size_sol = qraw / 1e9
                reserve_raw = parse_int_raw(b[11])
                reserve_sol = reserve_raw / 1e9 if reserve_raw is not None else None
                within = loc_delta is not None and 0 <= loc_delta <= FROZEN["entry_deadline_ms"]
                size_ok = FROZEN["min_first_print_sol"] <= size_sol < FROZEN["max_first_print_sol"]
                reserve_ok = reserve_sol is not None and reserve_sol >= FROZEN["min_liquidity_sol"]
                eligible = within and size_ok and reserve_ok
                if loc_delta is not None and 0 <= loc_delta <= FROZEN["entry_deadline_ms"]:
                    mig_summary["qual_within_150ms_local"] += 1
                else:
                    mig_summary["qual_outside_150ms_local"] += 1
                if sec_delta == 0:
                    mig_summary["qual_same_chain_second"] += 1
                elif sec_delta is not None:
                    mig_summary["qual_different_chain_second"] += 1
                if size_sol < FROZEN["min_first_print_sol"]:
                    mig_summary["qual_too_small"] += 1
                elif size_sol >= FROZEN["max_first_print_sol"]:
                    mig_summary["qual_too_large"] += 1
                else:
                    mig_summary["qual_size_in_range"] += 1
                if not reserve_ok:
                    mig_summary["qual_reserve_lt_30sol"] += 1
                if reserve_ok:
                    mig_summary["qual_reserve_ge_30sol"] += 1
                if b[1] == m["signature"]:
                    mig_summary["qual_same_tx_signature"] += 1
                if eligible:
                    mig_summary["eligible_frozen"] += 1
                    if len(mig_examples) < 3:
                        mig_examples.append(
                            {
                                "mint": m["mint"],
                                "toPool": m["toPool"],
                                "migration_line": m["line"],
                                "migration_localTimestamp": m["localTimestamp"],
                                "migration_timestamp": m["timestamp"],
                                "migration_block": m["block"],
                                "migration_txIndex": m["txIndex"],
                                "first_buy_line": b[0],
                                "first_buy_signature": b[1],
                                "first_buy_localTimestamp": b[5],
                                "first_buy_timestamp": b[4],
                                "local_delta_ms": loc_delta,
                                "chain_delta_ms": sec_delta,
                                "size_sol": size_sol,
                                "pre_trade_quoteInPool_sol": reserve_sol,
                                "pre_trade_tokensInPoolRaw": b[10],
                                "breakdown_len": b[14],
                            }
                        )
        if len(deltas_first_qual) < 1000 and gate and qual and firstq is not None and isinstance(firstq[5], int) and isinstance(m["localTimestamp"], int):
            deltas_first_qual.append(firstq[5] - m["localTimestamp"])
        if gate and qual and firstq is not None:
            qraw = parse_int_raw(firstq[8])
            if qraw is not None:
                first_size_sol.append(qraw / 1e9)
            reserve_raw = parse_int_raw(firstq[11])
            if reserve_raw is not None:
                first_reserve_sol.append(reserve_raw / 1e9)

    # report construction
    report: dict[str, Any] = {
        "hour": hour_label,
        "archive_key": archive_key,
        "file": str(path),
        "size_bytes": raw_size,
        "sha256": sha,
        "lines": lines,
        "nonempty_lines": nonempty_lines,
        "malformed_json_lines": malformed,
        "decompressed_utf8_bytes": decompressed_bytes,
        "parse_seconds": round(parse_seconds, 2),
        "counts_by_protocol": dict(sorted(counts_proto.items(), key=lambda kv: (-kv[1], kv[0]))),
        "counts_by_action": dict(sorted(counts_action.items(), key=lambda kv: (-kv[1], kv[0]))),
        "counts_by_protocol_action": dict(sorted(counts_pa.items(), key=lambda kv: (-kv[1], kv[0]))),
        "top_level_key_counts": dict(sorted(top_keys.items(), key=lambda kv: (-kv[1], kv[0]))),
        "breakdown_entry_key_counts": dict(sorted(bd_keys.items(), key=lambda kv: (-kv[1], kv[0]))),
        "address_stats": {k: dict(v) for k, v in sorted(address_stats.items())},
        "signature_stats": dict(signature_stats),
        "breakdown_trader_address": dict(bd_trader),
        "timestamps": {
            "presence": dict(ts_presence),
            "non_numeric": dict(ts_non_numeric),
            "min": ts_min,
            "max": ts_max,
            "local_outside_hour": local_outside_hour,
            "chain_hour_containment": dict(chain_containment),
            "local_minus_chain_ms": qstats(local_chain),
            "negative_local_minus_chain_events": negative_local_chain,
            "negative_local_minus_chain_examples": neg_lc_examples,
            "local_minus_pub_ms": qstats(local_pub),
            "pub_minus_recv_ms": qstats(pub_recv),
            "local_minus_recv_ms": qstats(local_recv),
            "pubUs_mod_1000": qstats(pubus_mod),
            "recvUs_mod_1000": qstats(recvus_mod),
            "pubUs_minus_pub_x1000": qstats(pubus_minus),
            "recvUs_minus_recv_x1000": qstats(recvus_minus),
            "micro_checks": dict(micro_checks),
        },
        "ordering": {
            **dict(ordering),
            "max_block_back": max_block_back,
            "max_local_ms_back": max_local_back,
            "examples": order_examples,
        },
        "signatures": {
            "unique_all_events": len(sig_pos),
            "unique_trade_signatures": len(trade_sig_set),
            "multi_position_signatures": len(sig_conflicts),
            "multi_position_conflict_events": sig_conflict_event_count,
            "examples": reorg_examples,
        },
        "duplicates": {
            "exact_raw_duplicate_lines": raw_dup_total,
            "exact_raw_duplicate_by_pa": dict(sorted(raw_dup_by_pa.items())),
            "canonical_duplicate_groups": len(dup_groups),
            "canonical_duplicate_extra_rows": sum(g[2] - 1 for g in dup_groups.values()),
            "canonical_group_size_histogram": {
                str(k): v
                for k, v in sorted(
                    Counter(g[2] for g in dup_groups.values()).items()
                )
            },
            "canonical_duplicate_extra_by_pa": dict(
                sorted(canonical_dup_extra_by_pa.items(), key=lambda kv: (-kv[1], kv[0]))
            ),
            "near_groups_span_lt_100_lines": near_groups,
            "near_extra_rows": near_extra,
            "far_groups_span_ge_100_lines": far_groups,
            "far_extra_rows": far_extra,
            "far_burst": burst_stats,
            "same_identity_differing_canonical_rows": sum(key_diff_by_pa.values()),
            "same_identity_differing_canonical_by_pa": dict(
                sorted(key_diff_by_pa.items(), key=lambda kv: (-kv[1], kv[0]))
            ),
            "same_identity_differing_examples": key_diff_examples,
            "pumpswap_swap_key_duplicate_groups": swap_key_dup_groups,
            "pumpswap_swap_key_duplicate_rows": swap_key_dup_rows,
            "pumpswap_swap_key_duplicate_blocks_sample": swap_dup_blocks,
        },
        "breakdown": {
            "length_histogram": {str(k): v for k, v in sorted(breakdown_len_hist.items())},
            "multi_breakdown_events_by_pa": dict(
                sorted(multi_bd_by_pa.items(), key=lambda kv: (-kv[1], kv[0]))
            ),
            "entries_total": bd_total,
            "missing_ixIndex_entries": bd_missing_ix,
            "missing_innerIndex_entries": bd_missing_inner,
            "ix_presence_by_protocol": {
                k: dict(v) for k, v in sorted(bd_ix_presence_by_protocol.items())
            },
            "action_mismatch_events": bd_action_mismatch_events,
            "mixed_buy_sell_events": bd_mixed_side_events,
            "out_of_order_ix_events": bd_out_of_order_events,
            "entries_raw_both_positive": bd_raw_both,
            "entries_raw_bad": bd_raw_bad,
            "entries_raw_bad_by_pa": dict(sorted(bd_bad_by_pa.items())),
            "entries_reserve_pair_present": bd_reserve_pair_present,
            "entries_reserve_pair_positive": bd_reserve_pair_positive,
            "entries_virtualQuote_present": bd_vq_present,
            "entries_virtualToken_present": bd_vt_present,
            "entries_both_virtual": bd_both_virtual,
            "entries_neither_virtual": bd_neither_virtual,
            "entries_userQuote_present": bd_user_quote_present,
            "entries_userToken_present": bd_user_token_present,
            "entries_fees_present": bd_fees_present,
            "entries_tokenFees_present": bd_token_fees_present,
        },
        "raw_amounts": {
            "trade_rows_raw": raw_trade_rows,
            "canonical_unique_trade_rows": len(trade_rows),
            "trades_total": trade_total,
            "trade_raw_bad_or_missing": trade_raw_bad_or_missing,
            "trade_raw_nonpositive_by_pa": dict(sorted(trade_raw_nonpositive_by_pa.items())),
            "single_bd_events_checked": trade_single_bd_checked,
            "single_bd_top_equal_bd0": trade_single_bd_equal_raw,
            "wsol_quote_float_raw_checked": float_raw_quote_checked,
            "wsol_quote_float_raw_mismatch": float_raw_quote_mismatch,
            "wsol_quote_float_raw_max_diff": float_raw_quote_max_diff,
            "multi_breakdown_top_vs_signed_net": dict(multi_relation),
            "multi_breakdown_relation_examples": multi_relation_examples,
        },
        "reserves": {
            "event_level_by_protocol": {
                k: dict(v) for k, v in sorted(reserve_event_presence.items())
            },
            "pumpswap": {
                "trade_actions": dict(ps),
                "quote_mint_counts": dict(ps_quote_mints),
                "quote_mint_non_wsol_distinct": len(ps_quote_non_wsol),
                "quote_mint_non_wsol_top": dict(ps_quote_non_wsol.most_common(10)),
                "quote_ge_30sol_all_quotes": ps_quote_ge_30sol,
                "wsol_quote_ge_30sol": ps_wsol_quote_ge_30sol,
                "breakdown_len_histogram": {str(k): v for k, v in sorted(ps_breakdown_len_hist.items())},
                "events_event_eq_first_bd_reserves": ps_event_eq_first_bd_res,
                "events_all_breakdown_entries_positive_reserves": ps_all_bd_reserves_positive,
                "virtual_event_field_presence": dict(ps_virtual_event),
                "virtual_breakdown_field_presence": dict(ps_virtual_bd),
                "event_virtualQuoteReservesRaw_parse": dict(ps_vq_parse),
                "event_virtualTokenReservesRaw_parse": dict(ps_vt_parse),
                "bd_virtualQuoteReservesRaw_parse": dict(ps_bd_vq_parse),
                "bd_virtualTokenReservesRaw_parse": dict(ps_bd_vt_parse),
                "event_vs_first_bd_vq": dict(ps_event_vs_first_vq),
                "event_vs_first_bd_vt": dict(ps_event_vs_first_vt),
                "wsol_quoteInPool_float_raw_checked": ps_float_reserve_checked,
                "wsol_quoteInPool_float_raw_mismatch": ps_float_reserve_mismatch,
                "wsol_quoteInPool_float_raw_max_diff": ps_float_reserve_max_diff,
                "inferred_token_decimals_wsol": {
                    str(k): v for k, v in sorted(ps_token_decimal_hist.items(), key=lambda kv: str(kv[0]))
                },
                "wsol_virtualQuoteReserves_raw_float_scale_matches": ps_vq_scale_ok,
                "wsol_virtualQuoteReserves_raw_float_scale_mismatches": ps_vq_scale_bad,
                "wsol_virtualTokenReserves_raw_float_scale_matches": ps_vt_scale_ok,
                "wsol_virtualTokenReserves_raw_float_scale_mismatches": ps_vt_scale_bad,
                "orientation_virtual_field": dict(ps_orient),
            },
        },
        "migrations": {
            "total": len(migrations),
            "by_protocol": dict(migrate_by_protocol),
            "by_toProtocol": dict(migrate_to_protocol),
            "by_pair": dict(migrate_pairs),
            "field_presence": {k: dict(v) for k, v in sorted(migration_field_presence.items())},
            "pumpfun_to_pumpswap": {
                **dict(sorted(mig_summary.items())),
                "first_postline_any_local_delta_ms": qstats(deltas_first_any),
                "first_postline_qual_local_delta_ms": qstats(deltas_first_qual),
                "first_postline_qual_size_sol": qfloat(first_size_sol),
                "first_postline_qual_pretrade_quoteInPool_sol": qfloat(first_reserve_sol),
                "eligible_examples": mig_examples,
            },
        },
    }

    return {
        "report": report,
        "trade_rows": trade_rows,
        "trade_sig_set": trade_sig_set,
        "all_sigs": set(sig_pos.keys()),
        "raw_trade_rows": raw_trade_rows,
    }


def analyze_pumpapi(path: Path, hour_label: str, shrine_all_sigs: set[str]) -> dict[str, Any]:
    """Stream one PumpAPI archive and keep compact rows for reconciliation."""
    t_start = time.time()
    raw_size = path.stat().st_size
    sha = sha256_file(path)

    counts_action: Counter[str] = Counter()
    counts_venue_action: Counter[str] = Counter()
    counts_venue: Counter[str] = Counter()
    trade_venue_rows: Counter[str] = Counter()
    breakdown_len_hist: Counter[int] = Counter()
    trade_rows_raw = 0
    sig_present = 0
    sig_missing = 0
    ts_present: Counter[str] = Counter()
    pa_only_flags: dict[str, int] = {}
    pa_only_event_by_action: Counter[str] = Counter()
    pa_only_event_by_venue_action: Counter[str] = Counter()
    pa_only_trade_rows_by_venue_action: Counter[str] = Counter()
    all_sigs: set[str] = set()
    trade_by_sig: dict[str, list[tuple[Any, ...]]] = defaultdict(list)
    lines = 0
    malformed = 0

    for line_no, line in enumerate(iter_zstd_lines(path), 1):
        lines += 1
        stripped = line.strip()
        if not stripped:
            continue
        try:
            e = orjson.loads(stripped)
        except Exception:
            malformed += 1
            continue
        if not isinstance(e, dict):
            malformed += 1
            continue
        action = e.get("action")
        venue = e.get("pool")
        counts_action[str(action)] += 1
        if venue is not None:
            counts_venue[str(venue)] += 1
            counts_venue_action[f"{venue}:{action}"] += 1
        for fld in ("timestamp", "localTimestamp"):
            if fld in e and e[fld] is not None:
                ts_present[fld] += 1
        sig = e.get("signature")
        if isinstance(sig, str) and sig:
            sig_present += 1
            all_sigs.add(sig)
        else:
            sig_missing += 1
        if isinstance(sig, str) and sig and sig not in shrine_all_sigs:
            flags = pa_only_flags.get(sig, 0)
            if action in ("buy", "sell"):
                if venue in ARCHIVE_SCOPE_PA_TRADE_VENUES:
                    flags |= 1
                elif venue in PA_LIVE_ONLY_TRADE_VENUES:
                    flags |= 2
                else:
                    flags |= 4
                pa_only_trade_rows_by_venue_action[f"{venue}:{action}"] += 1
            else:
                flags |= 8
            pa_only_flags[sig] = flags
            pa_only_event_by_action[str(action)] += 1
            pa_only_event_by_venue_action[f"{venue}:{action}"] += 1

        if action not in ("buy", "sell"):
            continue
        trade_rows_raw += 1
        if venue is not None:
            trade_venue_rows[str(venue)] += 1
        bd = e.get("breakdown")
        bd_len = len(bd) if isinstance(bd, list) else -1
        breakdown_len_hist[bd_len] += 1
        bds: list[tuple[Any, ...]] = []
        if isinstance(bd, list):
            for b in bd:
                if isinstance(b, dict):
                    bds.append((b.get("action"), b.get("trader"), b.get("quoteAmount"), b.get("tokenAmount")))
        row = (
            line_no,
            str(venue) if venue is not None else "",
            str(action),
            str(sig) if isinstance(sig, str) else "",
            e.get("poolId"),
            e.get("mint"),
            e.get("quoteMint"),
            e.get("block"),
            e.get("txIndex"),
            e.get("quoteAmount"),
            e.get("tokenAmount"),
            e.get("decimals"),
            e.get("quoteDecimals"),
            e.get("timestamp"),
            e.get("localTimestamp"),
            bd_len,
            tuple(bds),
            e.get("mayhemMode"),
        )
        trade_by_sig[str(sig)].append(row)

    pa_only_sig_class: Counter[str] = Counter()
    for flags in pa_only_flags.values():
        if flags & 1:
            pa_only_sig_class["has_archive_scope_trade_venue"] += 1
        elif flags & 2 and not (flags & 4):
            pa_only_sig_class["only_pa_live_only_trade_venues"] += 1
        elif flags & 4:
            pa_only_sig_class["has_other_trade_venue"] += 1
        else:
            pa_only_sig_class["no_trade_rows_only_auxiliary"] += 1

    report = {
        "hour": hour_label,
        "file": str(path),
        "size_bytes": raw_size,
        "sha256": sha,
        "lines": lines,
        "nonempty_lines": lines - malformed,
        "malformed_json_lines": malformed,
        "parse_seconds": round(time.time() - t_start, 2),
        "counts_by_action": dict(sorted(counts_action.items(), key=lambda kv: (-kv[1], kv[0]))),
        "counts_by_venue": dict(sorted(counts_venue.items(), key=lambda kv: (-kv[1], kv[0]))),
        "counts_by_venue_action": dict(
            sorted(counts_venue_action.items(), key=lambda kv: (-kv[1], kv[0]))
        ),
        "trade_rows_raw": trade_rows_raw,
        "trade_rows_by_venue": dict(sorted(trade_venue_rows.items(), key=lambda kv: (-kv[1], kv[0]))),
        "trade_signatures_unique": len(trade_by_sig),
        "signatures_present": sig_present,
        "signatures_missing_or_null": sig_missing,
        "unique_all_signatures": len(all_sigs),
        "timestamp_field_presence": dict(ts_present),
        "trade_breakdown_len_histogram": {
            str(k): v for k, v in sorted(breakdown_len_hist.items())
        },
        "shrine_only_signature_classification": dict(pa_only_sig_class),
        "shrine_only_signature_events_by_action": dict(
            sorted(pa_only_event_by_action.items(), key=lambda kv: (-kv[1], kv[0]))
        ),
        "shrine_only_signature_events_by_venue_action": dict(
            sorted(pa_only_event_by_venue_action.items(), key=lambda kv: (-kv[1], kv[0]))
        ),
        "shrine_only_signature_trade_rows_by_venue_action": dict(
            sorted(pa_only_trade_rows_by_venue_action.items(), key=lambda kv: (-kv[1], kv[0]))
        ),
    }
    return {
        "report": report,
        "trade_by_sig": trade_by_sig,
        "all_sigs": all_sigs,
    }


def _match_pa_row(
    sh_row: tuple[Any, ...], pa_rows: list[tuple[Any, ...]], venue: str
) -> tuple[tuple[Any, ...] | None, str]:
    candidates = [r for r in pa_rows if r[1] == venue]
    if not candidates:
        if pa_rows:
            return None, "no_pa_trade_same_sig_venue_but_sig_has_other_venue_trade"
        return None, "no_pa_trade_sig_absent_from_pa_trades"
    s_pool = sh_row[6]
    if len(candidates) == 1:
        r = candidates[0]
        if s_pool == r[4]:
            return r, "matched_exact_sig_venue_pool"
        if s_pool in PROGRAM_IDS:
            return r, "matched_sig_venue_single_fallback_shrine_pool_is_program_id"
        return r, "matched_sig_venue_single_fallback_pool_mismatch"
    pool_matches = [r for r in candidates if r[4] == s_pool]
    if len(pool_matches) == 1:
        return pool_matches[0], "matched_exact_sig_venue_pool"
    if len(pool_matches) > 1:
        return pool_matches[0], "ambiguous_multiple_pa_rows_same_sig_venue_pool"
    s_mint = sh_row[7]
    if s_mint:
        mint_matches = [r for r in candidates if r[5] == s_mint]
        if len(mint_matches) == 1:
            return mint_matches[0], "matched_sig_venue_mint_fallback"
    return candidates[0], "ambiguous_multiple_pa_rows_same_sig_venue"


def reconcile(shrinedata: dict[str, Any], padata: dict[str, Any], hour_label: str) -> dict[str, Any]:
    """Direct Shrine <-> PumpAPI reconciliation, separate from duplicate/quality scans."""
    sh_rows: list[tuple[Any, ...]] = shrinedata["trade_rows"]
    pa_by_sig: dict[str, list[tuple[Any, ...]]] = padata["trade_by_sig"]
    sh_trade_sigs = set(shrinedata["trade_sig_set"])
    pa_trade_sigs = set(pa_by_sig)
    common = sh_trade_sigs & pa_trade_sigs
    sh_only_sigs = sh_trade_sigs - pa_trade_sigs
    pa_only_sigs = pa_trade_sigs - sh_trade_sigs

    pa_only_trade_by_venue_action: Counter[str] = Counter()
    pa_only_trade_sig_class: Counter[str] = Counter()
    for sig in pa_only_sigs:
        rows = pa_by_sig[sig]
        venues = {r[1] for r in rows}
        if venues and venues <= PA_LIVE_ONLY_TRADE_VENUES:
            pa_only_trade_sig_class["only_pa_live_only_trade_venues"] += 1
        elif venues & ARCHIVE_SCOPE_PA_TRADE_VENUES:
            pa_only_trade_sig_class["includes_archive_scope_trade_venue"] += 1
        else:
            pa_only_trade_sig_class["other_venue"] += 1
        for r in rows:
            pa_only_trade_by_venue_action[f"{r[1]}:{r[2]}"] += 1

    sh_only_by_pa: Counter[str] = Counter()
    sh_only_sig_rows: Counter[str] = Counter()
    sh_only_has_any_pa_event: set[str] = set()
    for row in sh_rows:
        sig = row[3]
        if sig in sh_only_sigs:
            key = f"{row[1]}:{row[2]}"
            sh_only_by_pa[key] += 1
            sh_only_sig_rows[key] += 1
            if sig in padata["all_sigs"]:
                sh_only_has_any_pa_event.add(sig)

    sh_all = shrinedata["all_sigs"]
    pa_all = padata["all_sigs"]

    match_status: Counter[str] = Counter()
    by_proto: dict[str, Counter[str]] = defaultdict(Counter)
    examples: dict[str, list[dict[str, Any]]] = defaultdict(list)
    ps_recon: Counter[str] = Counter()
    ps_bd_len_shrine_hist: Counter[int] = Counter()
    ps_bd_len_pa_hist: Counter[int] = Counter()

    def add_example(kind: str, payload: dict[str, Any], limit: int = 2) -> None:
        arr = examples[kind]
        if len(arr) < limit:
            arr.append(payload)

    for srow in sh_rows:
        (
            s_line,
            s_proto,
            s_action,
            s_sig,
            s_block,
            s_tx,
            s_pool,
            s_mint,
            s_qm,
            s_q,
            s_t,
            s_qr,
            s_tr,
            s_local,
            s_ts,
            s_bdlen,
            s_bds,
        ) = srow
        venue = PROTOCOL_TO_PA_VENUE.get(s_proto)
        pc = by_proto[s_proto]
        pc["rows_canonical_unique"] += 1
        pc["rows_with_blank_mint"] += int(not (isinstance(s_mint, str) and s_mint))
        pc["rows_with_pool_program_id"] += int(isinstance(s_pool, str) and s_pool in PROGRAM_IDS)
        if venue is None:
            match_status["protocol_without_pa_venue_mapping"] += 1
            pc["unmapped_protocol"] += 1
            continue
        pa_rows = pa_by_sig.get(s_sig, [])
        prow, status = _match_pa_row(srow, pa_rows, venue)
        match_status[status] += 1
        pc[status] += 1
        if prow is None:
            continue
        (
            p_line,
            p_venue,
            p_action,
            p_sig,
            p_pool,
            p_mint,
            p_qm,
            p_block,
            p_tx,
            p_q,
            p_t,
            p_dec,
            p_qdec,
            p_ts,
            p_local,
            p_bdlen,
            p_bds,
            _p_mayhem,
        ) = prow
        pc["matched_rows"] += 1
        if isinstance(s_pool, str) and s_pool in PROGRAM_IDS:
            pc["matched_rows_shrine_pool_is_program_id"] += 1

        # orientation and action
        smint_present = isinstance(s_mint, str) and bool(s_mint)
        sqm_present = isinstance(s_qm, str) and bool(s_qm)
        pmint_present = isinstance(p_mint, str) and bool(p_mint)
        pqm_present = isinstance(p_qm, str) and bool(p_qm)
        if smint_present and sqm_present and pmint_present and pqm_present:
            if s_mint == p_mint and s_qm == p_qm:
                orient = "same"
            elif s_mint == p_qm and s_qm == p_mint:
                orient = "swapped"
            else:
                orient = "other_mismatch"
        elif not smint_present:
            orient = "shrine_mint_blank"
        else:
            orient = "other_missing_mint"
        pc[f"orientation_{orient}"] += 1
        action_relation = "same" if s_action == p_action else "opposite"
        pc[f"action_{action_relation}"] += 1
        pc[f"orient_{orient}_action_{action_relation}"] += 1

        qd: int | None = p_qdec if isinstance(p_qdec, int) else KNOWN_QUOTE_DECIMALS.get(p_qm)
        pdec: int | None = p_dec if isinstance(p_dec, int) else None
        sqr = parse_int_raw(s_qr)
        stokenraw = parse_int_raw(s_tr)
        if qd is not None and pdec is not None:
            q_aligned = near_value(p_q, sqr, qd)
            t_aligned = near_value(p_t, stokenraw, pdec)
            q_from_t = near_value(p_q, stokenraw, qd)
            t_from_q = near_value(p_t, sqr, pdec)
            if q_aligned and t_aligned:
                fp = "raw_aligned"
            elif q_from_t and t_from_q:
                fp = "raw_swapped"
            elif q_aligned or t_aligned:
                fp = "raw_partial_aligned"
            elif q_from_t or t_from_q:
                fp = "raw_partial_swapped"
            else:
                fp = "raw_mismatch"
            pc[fp] += 1
            pc[f"orient_{orient}_{fp}"] += 1
            if orient == "shrine_mint_blank" and fp == "raw_swapped":
                pc["blank_mint_raw_swapped"] += 1
        else:
            q_aligned = t_aligned = q_from_t = t_from_q = False
            fp = "raw_unchecked_quote_decimals"
            pc[fp] += 1

        if orient == "shrine_mint_blank":
            ui_direct = (
                is_num(s_q)
                and is_num(s_t)
                and is_num(p_q)
                and is_num(p_t)
                and abs(float(s_q) - float(p_q)) <= max(1e-9, abs(float(p_q)) * 1e-6)
                and abs(float(s_t) - float(p_t)) <= max(1e-9, abs(float(p_t)) * 1e-6)
            )
            ui_swapped = (
                is_num(s_q)
                and is_num(s_t)
                and is_num(p_q)
                and is_num(p_t)
                and abs(float(s_q) - float(p_t)) <= max(1e-9, abs(float(p_t)) * 1e-6)
                and abs(float(s_t) - float(p_q)) <= max(1e-9, abs(float(p_q)) * 1e-6)
            )
            if ui_direct:
                pc["blank_mint_ui_direct_match"] += 1
            if ui_swapped:
                pc["blank_mint_ui_swapped_match"] += 1
            if orient == "shrine_mint_blank" and fp == "raw_swapped":
                float_wrong_dec = (
                    near_value(s_q, sqr, qd)
                    and near_value(s_t, stokenraw, pdec)
                )
                if float_wrong_dec:
                    pc["blank_mint_floats_use_swapped_asset_decimals"] += 1
                add_example(
                    "blank_mint_swapped",
                    {
                        "protocol": s_proto,
                        "line": s_line,
                        "signature": s_sig,
                        "action_shrine": s_action,
                        "action_pa": p_action,
                        "mint_shrine": s_mint,
                        "quoteMint_shrine": s_qm,
                        "mint_pa": p_mint,
                        "quoteMint_pa": p_qm,
                        "pool_shrine": s_pool,
                        "pool_pa": p_pool,
                        "quoteAmount_shrine": s_q,
                        "tokenAmount_shrine": s_t,
                        "quoteAmountRaw_shrine": sqr,
                        "tokenAmountRaw_shrine": stokenraw,
                        "quoteAmount_pa": p_q,
                        "tokenAmount_pa": p_t,
                    },
                )
        if orient == "swapped":
            pc["swapped_orientation_rows"] += 1
            if action_relation == "opposite":
                pc["swapped_orientation_action_opposite"] += 1
            if fp == "raw_swapped":
                pc["swapped_orientation_raw_swapped"] += 1
            add_example(
                "swapped_orientation",
                {
                    "protocol": s_proto,
                    "line": s_line,
                    "signature": s_sig,
                    "mint_shrine": s_mint,
                    "quoteMint_shrine": s_qm,
                    "mint_pa": p_mint,
                    "quoteMint_pa": p_qm,
                    "action_shrine": s_action,
                    "action_pa": p_action,
                    "quoteAmount_shrine": s_q,
                    "tokenAmount_shrine": s_t,
                    "quoteAmount_pa": p_q,
                    "tokenAmount_pa": p_t,
                },
            )
        if isinstance(s_pool, str) and s_pool in PROGRAM_IDS:
            add_example(
                "shrine_pool_is_program_id",
                {
                    "protocol": s_proto,
                    "line": s_line,
                    "signature": s_sig,
                    "pool_shrine": s_pool,
                    "pool_pa": p_pool,
                    "mint_shrine": s_mint,
                    "mint_pa": p_mint,
                    "action_shrine": s_action,
                    "action_pa": p_action,
                },
            )
        elif status == "matched_sig_venue_single_fallback_pool_mismatch":
            add_example(
                "shrine_pool_mismatch_non_program_id",
                {
                    "protocol": s_proto,
                    "line": s_line,
                    "signature": s_sig,
                    "pool_shrine": s_pool,
                    "pool_pa": p_pool,
                    "mint_shrine": s_mint,
                    "mint_pa": p_mint,
                    "quoteMint_shrine": s_qm,
                    "quoteMint_pa": p_qm,
                    "action_shrine": s_action,
                    "action_pa": p_action,
                },
            )
        if orient == "other_mismatch":
            add_example(
                "orientation_other_mismatch",
                {
                    "protocol": s_proto,
                    "line": s_line,
                    "signature": s_sig,
                    "mint_shrine": s_mint,
                    "quoteMint_shrine": s_qm,
                    "mint_pa": p_mint,
                    "quoteMint_pa": p_qm,
                    "action_shrine": s_action,
                    "action_pa": p_action,
                },
            )

        # PumpSwap aggregate / per-breakdown comparison
        if s_proto == "PUMPSWAP":
            ps_recon["matched_rows"] += 1
            ps_bd_len_shrine_hist[s_bdlen] += 1
            ps_bd_len_pa_hist[p_bdlen] += 1
            is_multi = s_bdlen > 1
            ps_recon["multi_bd_rows" if is_multi else "single_bd_rows"] += 1
            ps_recon[f"top_action_{action_relation}_{'multi' if is_multi else 'single'}"] += 1
            if is_multi and s_action != p_action:
                ps_recon["multi_bd_top_action_opposite"] += 1
                add_example(
                    "pumpswap_multi_breakdown_top_action_opposite",
                    {
                        "protocol": s_proto,
                        "line": s_line,
                        "signature": s_sig,
                        "pool": s_pool,
                        "action_shrine": s_action,
                        "action_pa": p_action,
                        "shrine_top_quote": s_q,
                        "shrine_top_token": s_t,
                        "shrine_top_quoteRaw": sqr,
                        "shrine_top_tokenRaw": stokenraw,
                        "pa_top_quote": p_q,
                        "pa_top_token": p_t,
                        "shrine_breakdown_len": s_bdlen,
                        "pa_breakdown_len": p_bdlen,
                    },
                )
            if s_bdlen == p_bdlen and p_bdlen > 0:
                ps_recon["breakdown_length_equal_events"] += 1
                for sb, pb in zip(s_bds, p_bds):
                    s_ba, _s_ix, _s_inner, _s_trader, _s_bq, _s_bt, s_bqr, s_btr, _s_uq, _s_ut, s_uqr, s_utr, _s_qp, _s_tp, _s_vq, _s_vt = sb
                    p_ba, _p_trader, p_bq, p_bt = pb
                    ps_recon["breakdown_entries_compared"] += 1
                    ps_recon["bd_action_same" if s_ba == p_ba else "bd_action_opposite"] += 1
                    tok_pool = near_value(p_bt, s_btr, pdec)
                    tok_user = s_utr is not None and near_value(p_bt, s_utr, pdec)
                    tok_any = tok_pool or tok_user
                    q_pool = near_value(p_bq, s_bqr, qd)
                    q_user = s_uqr is not None and near_value(p_bq, s_uqr, qd)
                    q_any = q_pool or q_user
                    # PumpAPI mapping: buys use quoteAmountRaw; sells use userQuoteAmountRaw
                    # when present. Tokens: buys use userTokenAmountRaw when present; sells
                    # use tokenAmountRaw.
                    ps_recon["bd_token_match_poolside" if tok_pool else "bd_token_match_not_poolside"] += 1
                    ps_recon["bd_token_match_userside" if tok_user else "bd_token_match_not_userside"] += 1
                    ps_recon["bd_quote_match_poolside" if q_pool else "bd_quote_match_not_poolside"] += 1
                    ps_recon["bd_quote_match_userside" if q_user else "bd_quote_match_not_userside"] += 1
                    ps_recon["bd_token_match_any" if tok_any else "bd_token_any_mismatch"] += 1
                    ps_recon["bd_quote_match_any" if q_any else "bd_quote_any_mismatch"] += 1
                    q_src = (
                        "both"
                        if q_pool and q_user
                        else "poolside"
                        if q_pool
                        else "userside"
                        if q_user
                        else "neither"
                    )
                    t_src = (
                        "both"
                        if tok_pool and tok_user
                        else "poolside"
                        if tok_pool
                        else "userside"
                        if tok_user
                        else "neither"
                    )
                    ps_recon[f"bd_quote_source_{s_ba}_{q_src}"] += 1
                    ps_recon[f"bd_token_source_{s_ba}_{t_src}"] += 1
                    if s_ba == p_ba and tok_any and q_any:
                        ps_recon["bd_entry_fully_matched_any"] += 1
            elif p_bdlen > 0:
                ps_recon["breakdown_length_mismatch_events"] += 1
            # Does PumpAPI's own top-level equal the signed net of its breakdown?
            if isinstance(p_bds, tuple) and p_bds:
                pa_sq = pa_st = 0
                pa_ok = True
                for pb in p_bds:
                    p_ba, _p_trader, p_bq, p_bt = pb
                    if p_ba not in ("buy", "sell") or not is_num(p_bq) or not is_num(p_bt):
                        pa_ok = False
                        break
                    psgn = 1 if p_ba == "buy" else -1
                    pa_sq += psgn * float(p_bq) * (10 ** (qd or 0))
                    pa_st += psgn * float(p_bt) * (10 ** (pdec or 0))
                if pa_ok and qd is not None and pdec is not None:
                    mq = near_value(p_q, abs(pa_sq), qd)
                    mt = near_value(p_t, abs(pa_st), pdec)
                    ps_recon[
                        "pa_top_equals_pa_breakdown_signed_net_both"
                        if mq and mt
                        else "pa_top_equals_pa_breakdown_signed_net_partial"
                        if mq or mt
                        else "pa_top_ne_pa_breakdown_signed_net"
                    ] += 1
            top_pool_q = near_value(p_q, sqr, qd)
            top_pool_t = near_value(p_t, stokenraw, pdec)
            ps_recon[
                "top_poolside_raw_matches_pa_both"
                if top_pool_q and top_pool_t
                else "top_poolside_raw_matches_pa_partial"
                if top_pool_q or top_pool_t
                else "top_poolside_raw_mismatch_pa"
            ] += 1

    report = {
        "hour": hour_label,
        "trade_signature_coverage": {
            "shrine_trade_signatures": len(sh_trade_sigs),
            "pumpapi_trade_signatures": len(pa_trade_sigs),
            "intersection": len(common),
            "shrine_only": len(sh_only_sigs),
            "pumpapi_only": len(pa_only_sigs),
            "shrine_only_rows_by_protocol_action": dict(
                sorted(sh_only_by_pa.items(), key=lambda kv: (-kv[1], kv[0]))
            ),
            "shrine_only_signatures_with_any_pumpapi_event": len(sh_only_has_any_pa_event),
            "pumpapi_only_signature_classification": dict(pa_only_trade_sig_class),
            "pumpapi_only_rows_by_venue_action": dict(
                sorted(pa_only_trade_by_venue_action.items(), key=lambda kv: (-kv[1], kv[0]))
            ),
        },
        "all_event_signature_coverage": {
            "shrine_unique": len(sh_all),
            "pumpapi_unique": len(pa_all),
            "intersection": len(sh_all & pa_all),
            "shrine_only": len(sh_all - pa_all),
            "pumpapi_only": len(pa_all - sh_all),
            "pumpapi_only_classification": padata["report"]["shrine_only_signature_classification"],
            "pumpapi_only_events_by_action": padata["report"]["shrine_only_signature_events_by_action"],
            "pumpapi_only_events_by_venue_action": padata["report"][
                "shrine_only_signature_events_by_venue_action"
            ],
        },
        "row_matching": {
            "status_counts": dict(sorted(match_status.items(), key=lambda kv: (-kv[1], kv[0]))),
            "by_protocol": {
                k: dict(sorted(v.items(), key=lambda kv: (-kv[1], kv[0])))
                for k, v in sorted(by_proto.items())
            },
        },
        "pumpswap_reconciliation": {
            **dict(sorted(ps_recon.items())),
            "shrine_breakdown_len_histogram": {
                str(k): v for k, v in sorted(ps_bd_len_shrine_hist.items())
            },
            "pa_breakdown_len_histogram": {
                str(k): v for k, v in sorted(ps_bd_len_pa_hist.items())
            },
        },
        "examples": {k: v for k, v in sorted(examples.items())},
    }
    return report


def summarize_coverage(index_path: Path, availability_path: Path) -> dict[str, Any]:
    index = json.loads(index_path.read_text())
    avail = json.loads(availability_path.read_text())
    hours: list[str] = list(index.get("hours") or [])
    results: dict[str, Any] = avail.get("results") or {}
    month_counts: Counter[str] = Counter(h[:7] for h in hours)
    sorted_hours = sorted(hours)
    gaps: list[dict[str, Any]] = []
    for prev, cur in zip(sorted_hours, sorted_hours[1:]):
        pp = [int(x) for x in prev.split("/")]
        cp = [int(x) for x in cur.split("/")]
        # convert to hour index using UTC
        pstart = calendar.timegm((pp[0], pp[1], pp[2], pp[3], 0, 0, 0, 0, 0)) // 3600
        cstart = calendar.timegm((cp[0], cp[1], cp[2], cp[3], 0, 0, 0, 0, 0)) // 3600
        if cstart - pstart > 1:
            gaps.append({"after": prev, "before": cur, "missing_hours": cstart - pstart - 1})
    status_counts: Counter[str] = Counter()
    ok_hours: list[tuple[str, int]] = []
    for h, v in results.items():
        if isinstance(v, list) and v:
            status = str(v[0])
            status_counts[status] += 1
            if status == "200":
                size = v[1]
                try:
                    size_i = int(size) if size is not None else None
                except Exception:
                    size_i = int(float(size)) if size is not None else None
                if size_i is not None:
                    ok_hours.append((h, size_i))
    ok_hours.sort()
    runs: list[dict[str, Any]] = []
    for h, _ in ok_hours:
        parts = [int(x) for x in h.split("/")]
        hi = calendar.timegm((parts[0], parts[1], parts[2], parts[3], 0, 0, 0, 0, 0)) // 3600
        if not runs or hi != runs[-1]["_last"] + 1:
            runs.append({"start": h, "end": h, "hours": 1, "_first": hi, "_last": hi})
        else:
            runs[-1]["end"] = h
            runs[-1]["hours"] += 1
            runs[-1]["_last"] = hi
    for r in runs:
        r.pop("_first", None)
        r.pop("_last", None)
    sizes_sorted = sorted(s for _, s in ok_hours)
    size_rank = {h: i + 1 for i, (h, _) in enumerate(sorted(ok_hours, key=lambda x: x[1]))}
    by_day: dict[str, int] = defaultdict(int)
    for h, s in ok_hours:
        parts = [int(x) for x in h.split("/")]
        by_day[f"{parts[0]:04d}-{parts[1]:02d}-{parts[2]:02d}"] += s
    size_stats: dict[str, Any] = {}
    if sizes_sorted:
        n = len(sizes_sorted)
        size_stats = {
            "n": n,
            "min": sizes_sorted[0],
            "p25": sizes_sorted[round((n - 1) * 0.25)],
            "median": (
                sizes_sorted[n // 2]
                if n % 2
                else (sizes_sorted[n // 2 - 1] + sizes_sorted[n // 2]) / 2
            ),
            "p75": sizes_sorted[round((n - 1) * 0.75)],
            "max": sizes_sorted[-1],
            "mean": sum(sizes_sorted) / n,
        }
    sample_days = ("2026-12-05", "2026-12-20")
    return {
        "index": {
            "count": index.get("count"),
            "hours_len": len(hours),
            "first": sorted_hours[0] if sorted_hours else None,
            "last": sorted_hours[-1] if sorted_hours else None,
            "updatedAt": index.get("updatedAt"),
            "base": index.get("base"),
            "pattern": index.get("pattern"),
            "by_month": dict(sorted(month_counts.items())),
            "gaps_gt_one_hour": gaps,
        },
        "availability": {
            "checked_at_utc": avail.get("checked_at_utc"),
            "status_counts": dict(status_counts),
            "ok_count": len(ok_hours),
            "not_ok_count": sum(status_counts.values()) - len(ok_hours),
            "contiguous_ok_runs": runs,
            "reachable_first": ok_hours[0][0] if ok_hours else None,
            "reachable_last": ok_hours[-1][0] if ok_hours else None,
            "reachable_compressed_bytes": size_stats,
            "sample_hour_compressed_size_and_rank": {
                f"{d}_{h}": {
                    "size": results.get(f"{d.replace('-', '/')}/{h}", [None, None])[1],
                    "rank_smallest_first": size_rank.get(f"{d.replace('-', '/')}/{h}"),
                    "status": results.get(f"{d.replace('-', '/')}/{h}", [None])[0],
                }
                for d in sample_days
                for h in ("12",)
            },
            "reachable_compressed_bytes_by_day": {
                d: by_day[d] for d in sorted(by_day) if d in sample_days
            },
        },
    }


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=False, default=str) + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    cov = sub.add_parser("coverage", help="summarize saved index + availability JSON")
    cov.add_argument("--index-json", required=True)
    cov.add_argument("--availability-json", required=True)
    cov.add_argument("--out", required=True)

    runp = sub.add_parser("run", help="analyze Shrine hours and same-hour PumpAPI archives")
    runp.add_argument("--shrine-dir", required=True)
    runp.add_argument("--pumpapi-dir", required=True)
    runp.add_argument("--hours", nargs="+", required=True)
    runp.add_argument("--index-json")
    runp.add_argument("--availability-json")
    runp.add_argument("--out-dir", required=True)

    args = parser.parse_args(argv)
    if args.command == "coverage":
        cov_payload = summarize_coverage(Path(args.index_json), Path(args.availability_json))
        write_json(Path(args.out), cov_payload)
        print(json.dumps(cov_payload, indent=2, default=str))
        return 0

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "method": "src/historical_research/shrine_stage1.py run",
        "hours": {},
    }
    if args.index_json and args.availability_json:
        summary["coverage"] = summarize_coverage(Path(args.index_json), Path(args.availability_json))

    shrine_dir = Path(args.shrine_dir)
    pumpapi_dir = Path(args.pumpapi_dir)
    for label in args.hours:
        t0 = time.time()
        shrine_path = shrine_dir / f"{label}.jsonl.zst"
        pumpapi_path = pumpapi_dir / f"{label}.jsonl.zst"
        if not shrine_path.exists():
            raise SystemExit(f"missing Shrine archive: {shrine_path}")
        if not pumpapi_path.exists():
            raise SystemExit(f"missing PumpAPI archive: {pumpapi_path}")
        print(f"[{label}] analyzing Shrine ...", flush=True)
        sh_data = analyze_shrine(shrine_path, label)
        sh_report = sh_data["report"]
        write_json(out_dir / f"shrine_{label}.json", sh_report)
        print(
            f"[{label}] Shrine parsed in {sh_report['parse_seconds']}s: "
            f"{sh_report['lines']} lines, {sh_report['malformed_json_lines']} malformed",
            flush=True,
        )
        print(f"[{label}] analyzing PumpAPI ...", flush=True)
        pa_data = analyze_pumpapi(pumpapi_path, label, sh_data["all_sigs"])
        pa_report = pa_data["report"]
        write_json(out_dir / f"pumpapi_{label}.json", pa_report)
        print(
            f"[{label}] PumpAPI parsed in {pa_report['parse_seconds']}s: "
            f"{pa_report['lines']} lines",
            flush=True,
        )
        print(f"[{label}] reconciling ...", flush=True)
        recon = reconcile(sh_data, pa_data, label)
        write_json(out_dir / f"reconciliation_{label}.json", recon)
        summary["hours"][label] = {
            "shrine": sh_report,
            "pumpapi": pa_report,
            "reconciliation": recon,
            "elapsed_seconds": round(time.time() - t0, 2),
        }
        del sh_data, pa_data
        print(f"[{label}] done in {round(time.time() - t0, 2)}s", flush=True)

    write_json(out_dir / "stage1_summary.json", summary)
    print(f"wrote {out_dir / 'stage1_summary.json'}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
