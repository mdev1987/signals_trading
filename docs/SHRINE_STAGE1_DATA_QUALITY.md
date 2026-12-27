# Shrine Archive Coverage and Data Quality — Stage 1 Report

**Date:** 2026-12-27  
**Scope:** Shrine Historical Replay (`replay.shrine.trade/pump`) as an isolated,
additional historical research source; direct same-hour reconciliation against
PumpAPI (`replay.pumpapi.io`).  
**Decision:** **Conditional Go** for an isolated Stage 2 adapter limited to the
verified archive scope and gated protocols; **No-Go** for unrestricted Shrine
use, direct use of raw ORCA/METEORA trade fields, or replacing/merging PumpAPI.

This report is the consolidated, reproducible Stage 1 assessment. It supersedes
the earlier provisional Shrine probes. The assessment script is
[`src/historical_research/shrine_stage1.py`](../src/historical_research/shrine_stage1.py).

## 0. Isolation and safety

- No frozen strategy parameters, optimizer rules, PumpAPI archives, paper lane,
  App 28, VPS configuration, or live configuration were modified.
- All work was read-only against the downloaded archives and documentation.
- PumpAPI and Shrine remain separate sources with distinct provider identifiers,
  raw timestamps, and raw event payloads. No records were merged and no missing
  reserves were synthesized.
- Shrine `timestamp` is integer chain seconds. `localTimestamp`, `pub`, `recv`
  are server-side millisecond observation fields (with microsecond `pubUs` /
  `recvUs` also present in the Dec 20 archive), **not** chain execution time or
  bot receipt time.
- Base58 validation in the script decodes addresses to 32 bytes and signatures
  to 64 bytes; it does not use address/signature regexes.

## 1. Coverage and retrievability

### 1.1 Index vs. directly reachable hours

The saved Shrine index (`/tmp/opencode/shrine_assessment/index.json`, fetched
2026-12-26; index `updatedAt = 2026-12-26T22:00:29.313587094+00:00`) lists:

| Item | Value |
|---|---|
| Index count | 2,472 hours |
| Index range | `2026/09/14/15` → `2026/12/26/21` |
| Monthly index counts | 2026/09: 392; 2026/10: 738; 2026/11: 720; 2026/12: 622 |
| Index gaps > 1 hour | `2026/09/27/14` → `16` (1 missing); `2026/10/03/01` → `08` (6 missing) |
| August 2026 | absent (no `2026/08/*` hours) |

A direct HTTP HEAD scan of all 2,472 indexed objects
(`checked_at_utc = 2026-12-26T22:21:16Z`) found:

| Status | Hours | Share |
|---|---:|---:|
| HTTP 200 | 558 | 22.57% |
| HTTP 404 | 1,914 | 77.43% |

The 558 reachable hours form **one contiguous run**:
`2026/12/03/16` through `2026/12/26/21` (23.25 days). All 1,914 indexed hours
before `2026/12/03/16` returned HTTP 404. The index is therefore not a reliable
statement of retrievable coverage; direct reachability is the coverage gate.

Reachable-hour compressed sizes: min `200,833,557` bytes, p25 `277,244,985`,
median `311,965,807.5`, p75 `342,228,633`, max `423,209,334`, mean
`311,100,845.7` bytes.

### 1.2 Sample hours and verified files

Two representative UTC hours were assessed:

| Sample | Shrine index key | Shrine compressed size | Rank among 558 reachable (smallest first) | Full-day Shrine compressed total |
|---|---|---:|---:|---:|
| Dec 5, 2026 12:00 UTC | `2026/12/05/12` | 230,342,254 B | 18 / 558 | 6,633,986,275 B |
| Dec 20, 2026 12:00 UTC | `2026/12/20/12` | 267,336,592 B | 99 / 558 | 7,338,171,981 B |

These are lower-quartile compressed-size hours, chosen to exercise both a
smaller and a larger hour. They are **not** a probabilistic sample of the
archive and are not a substitute for a multi-day/multi-regime evaluation.

Verified archives (SHA-256 computed over the actual files):

| Hour | Provider | Bytes | SHA-256 | Valid JSON lines |
|---|---|---:|---|---:|
| 2026-12-05_12 | Shrine | 230,342,254 | `22cf3d36be13141134d7fd7f622fe5fd2f204a647ef0598a46e16dea388f7f09` | 845,359 |
| 2026-12-05_12 | PumpAPI | 545,187,738 | `3f021d067e50fc143dba6d0d5edb280e8322fe5564d33c99242e6a60030626da` | 2,266,116 |
| 2026-12-20_12 | Shrine | 267,336,592 | `a7cc0ad632f65a08fb678ccbdf4c077aab6add77397525644b5a07a926ea1fc4` | 898,788 |
| 2026-12-20_12 | PumpAPI | 450,750,761 | `7c4dd335406c4a37ffda2d9939be76ce72f628c1b8288a1ba6c3be3d219dbc4c` | 1,714,159 |

Malformed JSON lines: **0** in both Shrine hours and both PumpAPI hours. The
local PumpAPI corpus `/mnt/HDD/PumpAPI_Replay_Zst` contains only `2026-08-09`,
`2026-10-03..05`, `2026-11-08`, `2026-11-18..22`; it has no overlap with either
sample hour, so same-hour PumpAPI archives were retrieved from
`replay.pumpapi.io` for direct reconciliation.

## 2. Shrine event inventory

| Protocol | Dec 5 events | Dec 20 events |
|---|---:|---:|
| PUMPSWAP | 445,135 | 528,746 |
| ORCA | 215,257 | 57,681 |
| PUMPFUN | 80,312 | 76,782 |
| PUMPFUN_MAYHEM | 53,774 | 93,796 |
| METEORA | 44,962 | 130,707 |
| METEORA_DBC | 4,344 | 9,329 |
| STONKFUN | 918 | 288 |
| BONK | 638 | 1,238 |
| RAYDIUM | 19 | 221 |

| Action | Dec 5 | Dec 20 |
|---|---:|---:|
| buy | 475,243 | 534,195 |
| sell | 333,904 | 337,877 |
| sweep | 10,357 | 10,551 |
| claimCreatorFees | 19,681 | 7,068 |
| add | 2,394 | 3,514 |
| remove | 2,415 | 3,368 |
| create | 1,174 | 1,827 |
| createPool | 118 | 211 |
| migrate | 56 | 136 |
| curveComplete | 17 | 41 |

`RAYDIUM` appears only as `add`/`remove`/`createPool` (Dec 5: add 3, remove 9,
createPool 7; Dec 20: add 111, remove 107, createPool 3); there are zero
RAYDIUM `buy`/`sell` trades in either archive. See §7 for the documentation
scope check.

## 3. Timestamps, ordering, and identity quality

### 3.1 Timestamps

All events in both hours have numeric `timestamp`, `localTimestamp`, `pub`, and
`recv`. Dec 20 additionally has `pubUs` and `recvUs` on **all 898,788 events**;
Dec 5 has neither microsecond field.

| Metric | Dec 5 | Dec 20 |
|---|---:|---:|
| `localTimestamp` outside the UTC hour | 0 | 0 |
| chain `timestamp` before hour start / within hour | 16 / 845,343 | 19 / 898,769 |
| `localTimestamp − timestamp×1000` min / p50 / p95 / max (ms) | -404 / 656 / 1,126 / 6,283 | -445 / 663 / 1,128 / 2,070 |
| negative `localTimestamp − chain timestamp` events | 105 | 617 |
| `localTimestamp − pub` p50 / p95 / max (ms) | 0 / 1 / 16 | 0 / 1 / 10 |
| `pub − recv` p50 / p95 / max (ms) | 0 / 3 / 94 | 1 / 4 / 155 |
| `pubUs`/`recvUs` present, floor match, offset in 0..999 | absent | 898,788 / 898,788 / 898,788 for both fields |

Chain seconds can precede the nominal hour by up to a few seconds (16 and 19
events), and `localTimestamp` is consistently later than chain seconds. It is a
server observation timestamp, not a chain execution timestamp.

### 3.2 Observed stream order is not canonical chain order

| Ordering check (adjacent lines) | Dec 5 | Dec 20 |
|---|---:|---:|
| block decreases (max back) | 373 (25 blocks) | 36 (1 block) |
| same-block `txIndex` decreases | 215,176 | 267,840 |
| same-block `txIndex` repeats | 99,051 | 65,041 |
| `localTimestamp` decreases (max back) | 3,765 (10 ms) | 5,035 (44 ms) |

For chain order, sort by `block`, `txIndex`, and per-swap `ixIndex`/`innerIndex`
where available. For point-in-time replay, preserve observed stream line order
and `localTimestamp` separately.

### 3.3 Address and signature validation

Every populated address field decodes as a valid 32-byte base58 public key, and
every event signature decodes as a valid 64-byte base58 signature:

| Field / check | Dec 5 | Dec 20 |
|---|---|---:|
| top-level `signature` present / valid 64-byte | 845,359 / 845,359 | 898,788 / 898,788 |
| `txSigner` present / valid 32-byte | 845,359 / 845,359 | 898,788 / 898,788 |
| `pool` present / valid 32-byte | 825,622 / 825,622 | 891,584 / 891,584 |
| `quoteMint` present / valid 32-byte | 825,132 / 825,132 | 891,341 / 891,341 |
| `mint` present / valid 32-byte / missing or empty | 747,548 / 747,548 / 77,601 | 871,319 / 871,319 / 20,062 |
| `creator` present / valid / missing or empty | 20,971 / 20,971 / 2 | 9,101 / 9,101 / 5 |
| `owner` present / valid / missing or empty | 109 / 109 / 4,700 | 325 / 325 / 6,557 |
| `recipient` present / valid | 10,357 / 10,357 | 10,551 / 10,551 |
| `fromPool` / `toPool` present / valid | 56 / 56 each | 136 / 136 each |
| breakdown `trader` valid 32-byte / empty / invalid | 605,980 / 257,580 / 0 | 750,027 / 188,864 / 0 |

Syntax validity does **not** mean semantic validity: ORCA `pool` can be a token
program ID, and missing `mint` can coincide with swapped/mis-scaled amounts (see
§6). Both are quantified separately.

### 3.4 Duplicates, re-emissions, and reorgs

The script distinguishes exact raw-line duplicates, canonical payload
duplicates (identical JSON after removing only volatile fields
`localTimestamp`, `pub`, `recv`, `pubUs`, `recvUs`), near vs. far duplicate
spans, same-identity keys with differing payloads, swap-key duplicates, and
same-signature reorg positions.

| Duplicate check | Dec 5 | Dec 20 |
|---|---:|---:|
| Exact byte-identical raw lines | 50 | 194 |
| Exact raw duplicates by protocol:action | PUMPFUN:claimCreatorFees 47; PUMPSWAP:claimCreatorFees 3 | PUMPFUN:claimCreatorFees 129; RAYDIUM:remove 64; PUMPSWAP:claimCreatorFees 1 |
| Canonical duplicate groups | 1,494 | 95 |
| Canonical duplicate extra rows | 1,512 | 196 |
| Group-size histogram | `{2:1484, 3:5, 4:2, 5:3}` | `{2:31, 3:42, 4:12, 5:6, 6:3, 7:1}` |
| Near groups (span < 100 lines) / extra rows | 35 / 53 | 95 / 196 |
| Far groups (span ≥ 100 lines) / extra rows | 1,459 / 1,459 | 0 / 0 |
| Same-identity key with differing canonical payload (extra rows) | 4,295 | 4,937 |
| PumpSwap swap-key duplicate groups `(block,txIndex,pool,ixIndex,innerIndex)` | 1,047 | 0 |
| Signatures re-emitted at different `(block,txIndex)` | 2 signatures (4 events) | 0 |

Dec 5 has a **far re-emission burst** spanning lines `611321`–`616827`
(5,507 lines, blocks `477781518`–`477781618`, 101 distinct blocks). The span
contains 1,460 canonical duplicate rows (1,459 far-group duplicates plus one
near duplicate inside the span) and 4,047 unique/first rows. All 1,047 PumpSwap
swap-key duplicates are inside this burst. Dec 20 duplicates are all near-line
claim-fee/RAYDIUM-remove re-emissions.

The same-identity differing-payload count is **not** a deduplication key:
legitimate repeated `sweep`/`ORCA add`/`ORCA remove` rows can share signature,
block, tx, pool, and mint while differing in amounts/slices/position. Only
exact/canonical payload duplicates are removed for reconciliation; raw rows are
preserved.

Dec 5 contains two reorg-like signature pairs (both blocks `477775925` →
`477775936`):

- `51CkJNA1…` (sell, pool `2RSfpk…`, mint `HuY8…pump`), positions
  `(477775925, 312)` and `(477775936, 207)`.
- `4sKtFWy1…` (buy, pool `BW6QD…`, mint `9xtn8…pump`), positions
  `(477775925, 210)` and `(477775936, 225)`.

Per Shrine documentation, the later block is normally the surviving chain
transaction. Stage 2 must detect this condition and either retain the later
block or mark the event ambiguous; it must not silently double-count both.

## 4. Amounts, breakdowns, and reserves

### 4.1 Raw amounts and breakdown integrity

| Check | Dec 5 | Dec 20 |
|---|---:|---:|
| Trade rows / canonical-unique trade rows | 809,147 / 807,717 | 872,072 / 872,072 |
| Trades with missing/nonpositive raw amount | 4,679 | 6,861 |
| Bad raw by protocol:action (top) | ORCA buy 1,284; ORCA sell 1,180; METEORA buy 1,169; METEORA sell 587; PUMPFUN buy 4; PUMPFUN sell 4; PUMPSWAP buy 450; PUMPSWAP sell 1 | ORCA buy 1,583; ORCA sell 1,618; METEORA buy 3,061; METEORA sell 320; PUMPFUN buy 14; PUMPFUN_MAYHEM buy 24; PUMPFUN_MAYHEM sell 2; PUMPSWAP buy 112; PUMPSWAP sell 126; METEORA_DBC sell 1 |
| Single-breakdown top raw == breakdown[0] raw | 756,480 / 756,480 | 806,215 / 806,215 |
| WSOL-quote top float == raw/1e9 (mismatches) | 695,382 checked / 0 | 805,368 checked / 0 |
| Breakdown entries with bad/missing raw | 4,026 / 863,560 | 3,919 / 938,891 |
| Multi-breakdown events: top raw == `abs(signed net)` | 52,667 / 52,667 | 65,857 / 65,857 |
| Multi-breakdown action matches net token sign | 52,068 | 63,030 |
| Multi-breakdown net token == 0 (action falls back to quote/first swap) | 599 | 2,827 |

Breakdown length histogram (events with a breakdown list):

| Length | Dec 5 | Dec 20 |
|---:|---:|---:|
| 1 | 756,480 | 806,215 |
| 2 | 51,675 | 65,430 |
| 3 | 261 | 46 |
| 4 | 719 | 310 |
| 5 | 2 | 10 |
| 6 | 9 | 46 |
| 7 | 1 | 8 |
| 8 | 0 | 7 |

All PumpSwap breakdown entries have both `ixIndex` and `innerIndex` present
(Dec 5: 491,196; Dec 20: 582,281), as do PumpFun/PumpFun-Mayhem entries. Missing
index entries (263,396 / 199,508) come from other protocols/events where the
index is not emitted.

### 4.2 PumpSwap reserve snapshots and per-swap association

PumpSwap is the strongest part of the Shrine archive for execution research:

| Check | Dec 5 | Dec 20 |
|---|---:|---:|
| PumpSwap trades (buy / sell) | 439,006 (293,403 / 145,603) | 523,286 (344,024 / 179,262) |
| WSOL quote / non-WSOL quote | 420,962 / 18,044 | 498,494 / 24,792 |
| Distinct non-WSOL quote mints | 306 | 258 |
| Event raw reserve pair positive | 439,006 / 439,006 | 523,286 / 523,286 |
| Event reserves equal first breakdown reserves | 439,006 / 439,006 | 523,286 / 523,286 |
| All breakdown entries have positive reserve pairs | 439,006 / 439,006 | 523,286 / 523,286 |
| WSOL `quoteInPool` float/raw mismatches | 0 / 420,962 | 0 / 498,494 |
| WSOL events with `quoteInPoolRaw ≥ 30 SOL` | 413,540 | 473,146 |
| All-quote events with `quoteInPoolRaw ≥ 30 SOL` | 419,568 | 478,550 |
| Breakdown length histogram `{1,2,3,4}` | `{388402, 49718, 186, 700}` | `{464792, 58242, 3, 249}` |

Virtual reserve fields are mutually exclusive per event:

| Event virtual field | Dec 5 | Dec 20 |
|---|---:|---:|
| only `virtualQuoteReserves` | 204,354 (WSOL 186,310 + non-WSOL 18,044) | 251,324 (WSOL 226,532 + non-WSOL 24,792) |
| only `virtualTokenReserves` | 234,652 (all WSOL) | 271,962 (all WSOL) |
| both / neither | 0 / 0 | 0 / 0 |

Raw/float scaling checks passed on every WSOL event: `virtualQuoteReservesRaw`
matched `virtualQuoteReserves × 1e9` on 186,310 / 226,532; `virtualTokenReservesRaw`
matched `virtualTokenReserves × 10^tokenDecimals` on 234,652 / 271,962 (token
decimals inferred from `tokensInPoolRaw`/`tokensInPool`; mostly 6, with 2/4/5/8/9
also observed). Virtual values are signed and frequently negative:

| Event virtual raw sign | Dec 5 | Dec 20 |
|---|---:|---:|
| `virtualQuoteReservesRaw`: positive / zero / negative | 191,046 / 2,359 / 10,949 | 238,263 / 791 / 12,270 |
| `virtualTokenReservesRaw`: positive / zero / negative | 0 / 85,024 / 149,628 | 0 / 80,079 / 191,883 |

Event virtual fields equal the first breakdown's virtual fields on all events
(Dec 5: 204,354 `vq`, 234,652 `vt`; Dec 20: 251,324 `vq`, 271,962 `vt`).
Breakdown entries likewise carry one virtual field per entry (Dec 5:
`vq 209,507`, `vt 281,689`; Dec 20: `vq 257,902`, `vt 324,379`). The field type
(`virtualQuoteReserves` vs. `virtualTokenReserves`) identifies the reserve-side
convention; do not assume one field name for all PumpSwap pools.

Non-WSOL quote mints are not SOL-denominated and must fail any frozen WSOL-only
gate (e.g. top non-WSOL quotes include `3NZ9…`/SOL, `EPjF…`/USDC,
`SPCX…`, `pumpCm…`, and many others). Reserves for ORCA/METEORA/DBC/BONK/
STONKFUN trades are absent at event level in these archives; they must not be
synthesized.

## 5. Migration-to-first-BUY reconstruction

### 5.1 Migration inventory and field completeness

| Metric | Dec 5 | Dec 20 |
|---|---:|---:|
| Total migrations | 56 | 136 |
| PUMPFUN → PUMPSWAP | 17 | 40 |
| METEORA_DBC → METEORA | 39 | 96 |
| `quoteMint` present / missing on all migrations | 39 / 17 | 96 / 40 |
| `quoteMint` missing on PUMPFUN→PUMPSWAP | 17 / 17 | 40 / 40 |
| `quoteInPool` / `quoteInPoolRaw` missing on all migrations | 56 / 56 | 136 / 136 |
| `fromPool`, `toPool`, `mint` valid 32-byte | all | all |
| `launchpad` present / missing | 23 / 33 | 40 / 96 |

For every PUMPFUN→PUMPSWAP migration, a same-transaction `createPool` exists:

- Exact one `createPool` with same `signature`, `block`, `txIndex`,
  `pool == toPool`, and matching `mint`: **17/17** Dec 5, **40/40** Dec 20.
- Migration `quoteAmount` equals `createPool.quoteInPool`: 14/17 Dec 5,
  36/40 Dec 20; the 3 / 4 differences are exactly the non-WSOL destination quote
  mints (where migration and pool quote units differ).
- Therefore migration events alone are insufficient for quote/WSOL/opening
  reserve gates; **same-transaction `createPool` enrichment is mandatory**.

### 5.2 Frozen-rule gate and post-migration BUY timing

Applying the frozen Stage-1 gate concepts to PumpSwap destinations:

| Check | Dec 5 | Dec 20 |
|---|---:|---:|
| Destination `createPool` quoteMint WSOL | 14 | 36 |
| Destination `createPool` quoteMint non-WSOL | 3 | 4 |
| `createPool.quoteInPoolRaw ≥ 30×10^9` (raw threshold) | 10 | 22 |
| WSOL AND opening reserve ≥ 30 SOL (`gate_eligible`) | 10 | 19 |
| Post-migration-line WSOL BUY exists | 14 / 17 | 36 / 40 |
| No post-migration-line WSOL BUY | 3 | 4 |
| Pre-migration-line WSOL BUY present | 2 | 0 |
| Same-transaction BUY emitted before migration line | 2 | 0 |
| Naive time pick would choose pre-line BUY over post-line | 2 | 0 |
| Gate-eligible migrations with qualifying BUY (`≥ 0.01 SOL`) | 10 / 10 | 19 / 19 |
| First qualifying BUY within 150 ms (`localTimestamp`) | 10 | 15 |
| First qualifying BUY outside 150 ms | 0 | 4 |
| Qualifying BUY size `< 0.5 SOL` / in `[0.5, 10)` / `≥ 10 SOL` | 7 / 1 / 2 | 8 / 4 / 7 |
| Qualifying BUY pre-trade reserve ≥ 30 SOL | 10 | 19 |
| Qualifying BUY same chain second as migration | 9 | 19 |
| Qualifying BUY different chain second | 1 | 0 |
| Eligible under frozen rules (`WSOL`, reserve ≥ 30 SOL, post-line, ≤150 ms, size in range) | **1** | **1** |

Authoritative examples:

- Dec 5 eligible: migration line `624397` (mint `HnGWZF8i…`, pool
  `9GQgt2Ax…`, block `477781813`, tx `95`, `localTimestamp 1796474716621`) →
  first post-line qualifying BUY line `624409`, size `0.6 SOL`, pre-trade
  reserve `67.488720703 SOL`, local delta `52 ms`, chain delta `0 ms`.
- Dec 20 eligible: migration line `364383` (mint `2sbTk9Rg…`, pool
  `47dcSvm4…`, block `483800113`, tx `23`, `localTimestamp 1797769395922`) →
  first post-line qualifying BUY line `364386`, size `1.0 SOL`, pre-trade
  reserve `68.373785039 SOL`, local delta `2 ms`, chain delta `0 ms`.
- Dec 5 pre-line example: migration line `90026` has same-transaction pre-line
  BUY lines `90024`/`90025`; a timestamp-only naive selection can pick a pre-line
  event. The first qualifying post-line BUY is line `90035` (size `0.411261 SOL`,
  reserve `91.597681784 SOL`, local delta `67 ms`, ineligible by size).

**Stage 2 requirement:** filter candidate BUYs by observed stream line strictly
after the migration line (and validate chain order separately), not by
`localTimestamp >= migration.localTimestamp` alone. Use `createPool` opening
`quoteMint`/reserves for the WSOL and 30 SOL gates; use BUY event pre-trade
`quoteInPoolRaw` for the reserve gate; preserve both local-delta and chain-time
fields.

## 6. Shrine ↔ PumpAPI reconciliation

PumpAPI includes live-only venues and auxiliary actions that Shrine does not
archive. Reconciliation is therefore scope-aware and never compares raw line
counts.

### 6.1 PumpAPI scope

| PumpAPI action | Dec 5 | Dec 20 |
|---|---:|---:|
| transfer | 1,109,421 | 700,467 |
| buy | 606,722 | 579,723 |
| sell | 469,296 | 399,222 |
| changeLiquidity | 27,989 | 11,000 |
| leaders | 16,831 | 16,634 |
| add | 15,244 | 0 |
| remove | 12,745 | 0 |
| distributeFees | 6,517 | 4,912 |
| create | 1,173 | 1,825 |
| createPool | 107 | 177 |
| migrate | 57 | 136 |
| createConfig | 14 | 63 |

PumpAPI trade rows: **1,076,018** Dec 5 / **1,003,919** Dec 20; unique trade
signatures **902,883** / **878,498**. PumpAPI signatures are null only on
`leaders` rows (16,831 / 16,634). Trade venues in PumpAPI:

| Venue | Scope vs. Shrine archive | Dec 5 trade rows | Dec 20 trade rows |
|---|---|---:|---:|
| pump-amm | PUMPSWAP (archive) | 438,060 | 523,279 |
| pump | PUMPFUN / PUMPFUN_MAYHEM (archive) | 107,408 | 154,528 |
| orca-whirlpool | ORCA (archive) | 174,387 | 46,284 |
| meteora-damm-v2 | METEORA (archive) | 44,874 | 130,652 |
| meteora-launchpad | METEORA_DBC (archive) | 4,246 | 9,059 |
| raydium-launchpad | BONK / STONKFUN (archive) | 1,535 | 1,503 |
| raydium-clmm | PA live-only trade venue | 137,914 | 42,703 |
| raydium-v4 | PA live-only trade venue | 31,865 | 21,333 |
| raydium-cpmm | PA live-only trade venue | 17,279 | 9,825 |
| meteora-dlmm | PA live-only trade venue | 99,024 | 26,003 |
| meteora-dlmm-pro | PA live-only trade venue | 6,259 | 11,966 |
| meteora-damm-v1 | PA live-only trade venue | 13,167 | 1,810 |

### 6.2 Signature coverage

| Trade-signature metric | Dec 5 | Dec 20 |
|---|---:|---:|
| Shrine unique trade signatures | 718,595 | 820,555 |
| PumpAPI unique trade signatures | 902,883 | 878,498 |
| Intersection | 717,471 | 818,923 |
| Shrine-only | 1,124 | 1,632 |
| PumpAPI-only | 185,412 | 59,575 |
| PumpAPI-only: only PA live-only trade venues | 185,397 | 59,555 |
| PumpAPI-only: includes an archive-scope trade venue | 15 | 20 |
| Shrine-only signatures with any PumpAPI event (any action) | 1,111 | 1,594 |

PumpAPI-only archive-scope rows are tiny residuals: Dec 5 `orca-whirlpool`
buy 7 / sell 7 and `meteora-launchpad` sell 2; Dec 20 `orca-whirlpool` sell 8 /
buy 3, `pump` buy 4 / sell 1, `meteora-launchpad` buy 2 / sell 2,
`raydium-launchpad` buy 1. Shrine-only trade signatures are dominated by
`PUMPFUN_MAYHEM:buy` (613 / 940) and `PUMPFUN:buy` (399 / 498), plus smaller
counts in PUMPFUN sells, METEORA_DBC, BONK, STONKFUN, and a few PUMPSWAP rows.

All-event signature comparison (auxiliary actions included) is deliberately not
expected to match: Dec 5 Shrine 741,762 vs. PumpAPI 1,756,132 unique
signatures; Dec 20 831,081 vs. 1,409,550. PumpAPI-only signatures classify as:
Dec 5 849,286 auxiliary/no-trade, 185,380 live-only trade, 15 archive-scope
trade; Dec 20 525,665 auxiliary/no-trade, 59,543 live-only trade, 20
archive-scope trade. Auxiliary actions (`transfer`, `leaders`, `changeLiquidity`,
`distributeFees`, `createConfig`, etc.) have different provider schemas and must
be excluded from trade reconciliation.

### 6.3 Row-level matching and protocol anomalies

Canonical-unique Shrine trade rows matched to PumpAPI trade rows by
signature + mapped venue + `poolId` (with explicit fallback flags):

| Match status | Dec 5 | Dec 20 |
|---|---:|---:|
| exact signature + venue + pool | 770,524 | 865,074 |
| matched by single sig+venue, Shrine `pool` is a program ID | 22,915 | 4,130 |
| matched by single sig+venue, non-program pool mismatch | 12,394 | 924 |
| ambiguous multiple PA rows same sig+venue | 584 | 7 |
| no PA trade for sig (absent from PA trades) | 1,125 | 1,645 |
| no PA trade same venue (sig has other-venue PA trade) | 175 | 292 |

Per-protocol reconciliation summary (canonical-unique Shrine rows):

| Protocol | Dec 5 rows / matched | Dec 5 anomalies | Dec 20 rows / matched | Dec 20 anomalies |
|---|---:|---|---:|---|
| PUMPSWAP | 438,068 / 438,063 | action opposite 258; orientation same 438,063; raw aligned 132,734 / partial aligned 305,329 | 523,286 / 523,279 | action opposite 234; orientation same 523,279; raw aligned 136,729 / partial 386,550 |
| PUMPFUN | 55,661 / 55,111 | action opposite 4; orientation same 55,111; raw aligned 119 / partial 54,992 | 63,649 / 62,899 | action opposite 0; orientation same 62,893 / other mismatch 6; raw aligned 121 / partial 62,759 / mismatch 19 |
| PUMPFUN_MAYHEM | 53,033 / 52,313 | action same 52,313; raw aligned 32,347 / partial 19,966 | 92,737 / 91,630 | action opposite 3; orientation same 91,629 / other 1; raw aligned 65,896 / partial 25,733 |
| ORCA | 210,269 / 210,269 | blank mint 72,377; pool program ID 23,404; action opposite 51,538; raw aligned 140,241 / swapped 35,866 / partial aligned 15,429 / partial swapped 10,497 / mismatch 8,236 | 51,119 / 51,119 | blank mint 13,639; pool program ID 4,131; action opposite 11,245; raw aligned 39,020 / swapped 8,524 / partial aligned 1,430 / partial swapped 1,164 / mismatch 981 |
| METEORA | 44,884 / 44,882 | blank mint 5,063; action opposite 749; raw aligned 36,404 / swapped 397 / partial aligned 7,308 / partial swapped 326 / mismatch 447 | 130,652 / 130,652 | blank mint 6,392; action opposite 105; raw aligned 79,568 / swapped 92 / partial aligned 50,741 / partial swapped 9 / mismatch 242 |
| METEORA_DBC | 4,257 / 4,244 | orientation other mismatch 359 (quoteMint differs); raw aligned 3,960 / partial 284 | 9,116 / 9,055 | orientation other mismatch 431; raw aligned 8,336 / partial 719 |
| BONK | 631 / 625 | blank mint 28 (all raw aligned); action same 625 | 1,227 / 1,217 | blank mint 17 (all raw aligned); action same 1,217 |
| STONKFUN | 914 / 910 | blank mint 6 (all raw aligned); action same 910 | 286 / 284 | blank mint 3 (all raw aligned); action same 284 |

**Correction to a provisional check:** STONKFUN/BONK pool equality is not a
Shrine defect. With correct signature+venue+pool matching, STONKFUN pools match
910/910 (Dec 5) and 284/284 (Dec 20), and BONK pools match 625/625 and
1,217/1,217. The earlier low STONKFUN count was a provisional matching bug.

### 6.4 ORCA and METEORA field-quality defects

These are real Shrine archive field defects, not just PA fee differences:

- **ORCA blank `mint`**: 72,377 rows Dec 5 / 13,639 rows Dec 20. Within those,
  15,292 / 4,810 have raw amount labels swapped relative to PumpAPI, and
  14,792 / 4,714 have UI floats scaled with the opposite asset's decimals
  (e.g. Shrine quote raw USDC scaled by SOL 1e9; Shrine token raw SOL scaled by
  6). 30,548 / 6,813 blank-mint rows also have opposite action labels. Not every
  blank-mint row is corrupt (22,923 / 5,261 are raw aligned and 41,829 / 6,826
  have same action), so Stage 2 must gate on row-level consistency, not just
  blank-mint presence.
- **ORCA pool field**: 23,404 / 4,131 rows use a token program ID
  (`TokenkegQfeZ…` or `TokenzQdBNbL…`) as `pool`; a further 12,394 / 918 rows
  have a non-program pool mismatch and 584 / 7 are ambiguous multi-row matches.
  The PA `poolId` must be recovered by signature+venue+pool association or the
  row quarantined.
- **ORCA reversed orientation**: 13,728 / 2,570 rows have Shrine
  `mint=WSOL`, `quoteMint=coin` while PA has `mint=coin`, `quoteMint=WSOL`;
  13,685 / 2,570 of these are action-opposite and raw-swapped. This is a
  systematic SOL-base orientation convention and must be normalized explicitly
  (swap sides and invert action), not treated as random corruption.
- **METEORA**: blank `mint` 5,064 / 6,392 (matched blank-orientation 5,063 / 6,392); action opposite 749 / 105; raw
  swapped 397 / 92; partial swapped 326 / 9; raw mismatch 447 / 242. Blank-mint
  rows show the same swapped/mis-scaled pattern (322 / 82 raw-swapped; 313 / 79
  use swapped asset decimals). Four / six METEORA rows also have fully swapped
  orientation.
- **METEORA_DBC**: 359 / 431 rows have a Shrine vs. PumpAPI `quoteMint`
  mismatch (e.g. Shrine `EHeZ…`/`QEnY…`/`31t2…` vs. PA USDC/SOL/USDT); action
  matches, and 202 / 127 are raw aligned while 157 / 304 are partial. Do not
  trust METEORA_DBC `quoteMint` without cross-checking.
- **BONK / STONKFUN**: a small number of blank `mint` rows (28/17 and 6/3) still
  have aligned raw amounts and same action; these are lower risk but still need
  field validation.

Representative ORCA blank-mint example (Dec 5 line 39, signature
`2jj9DRpk…`): Shrine `action=sell`, `mint=""`, `quoteMint=SOL`,
`quoteAmount=0.013865471` (`quoteAmountRaw=13865471`),
`tokenAmount=246.0` (`tokenAmountRaw=246000000`); PumpAPI `action=buy`,
`mint=USDC`, `quoteMint=SOL`, `quoteAmount=0.246`, `tokenAmount=13.865471`.
Raw quantities are present but assigned to the opposite side and scaled with the
wrong decimals.

Representative ORCA reversed-orientation example (Dec 5 line 33, signature
`RCDT5tGM…`): Shrine `mint=SOL`, `quoteMint=USDC`, `action=sell`,
`quoteAmount=1929.47638`, `tokenAmount=34.237754294`; PumpAPI `mint=USDC`,
`quoteMint=SOL`, `action=buy`, `quoteAmount=34.237754294`,
`tokenAmount=1929.47638`. Values are internally consistent for Shrine's
orientation; normalization must swap sides/action.

### 6.5 PumpSwap per-breakdown reconciliation and netting

PumpSwap matches almost perfectly when compared at the **per-breakdown** level:

| PumpSwap check | Dec 5 | Dec 20 |
|---|---:|---:|
| Matched canonical rows | 438,063 | 523,279 |
| Events with equal Shrine/PA breakdown length | 438,063 / 438,063 | 523,279 / 523,279 |
| Breakdown entries compared | 490,145 | 582,274 |
| Entry action match / opposite | 490,144 / 1 | 582,273 / 1 |
| Entry quote matches either `quoteAmountRaw` or `userQuoteAmountRaw` | 490,144 | 582,274 |
| Entry token matches either `tokenAmountRaw` or `userTokenAmountRaw` | 490,144 | 582,274 |
| Entry fully matched (action + quote + token via either field) | 490,142 | 582,273 |
| PA top equals signed net of PA breakdowns | 438,063 / 438,063 | 523,279 / 523,279 |

The two amount fields are not interchangeable globally; the adapter must map
per entry and preserve the raw fields. For example Dec 5 quote source counts by
breakdown action: buy `poolside-only 244,575`, `userside-only 54,287`, `both
729`; sell `poolside-only 108,255`, `userside-only 81,971`, `both 327`, `neither
1`. Token source counts: buy `poolside-only 126,768`, `userside-only 172,822`,
`neither 1`; sell `poolside-only 150,824`, `userside-only 39,730`. Dec 20 has
the same pattern (buy quote poolside-only 284,448 / userside-only 62,654; sell
quote poolside-only 131,390 / userside-only 100,754; token buy poolside-only
156,575 / userside-only 192,989; sell poolside-only 172,537 / userside-only
60,173). PumpAPI appears to select the trader-side/pre-fee program amount
according to the PumpSwap instruction convention; Shrine carries both fields
and top-level pool-side nets.

Top-level multi-breakdown differences are expected and must not be compared as
one number:

- Shrine top-level `quoteAmountRaw`/`tokenAmountRaw` equal
  `abs(signed net)` of its breakdown entries for all multi-breakdown events
  (52,667 Dec 5; 65,857 Dec 20). Action follows net token sign except when net
  token is zero (599 / 2,827 events), where it falls back to quote/first-swap
  semantics.
- PA top-level amounts equal the signed net of PA breakdown amounts on all
  matched PumpSwap events (438,063 / 523,279).
- Because Shrine top-level is pool-side pre-fee and PA top-level is trader-side
  net, Shrine top raw matches PA top raw on both sides for only 132,734 / 438,063
  (30.3%) Dec 5 and 136,729 / 523,279 (26.1%) Dec 20; partial matches are
  305,329 / 386,550.
- PA top-level `action` is opposite Shrine top-level `action` on 258 / 438,063
  Dec 5 and 234 / 523,279 Dec 20, almost entirely multi-breakdown events
  (257 / 50,497 and 233 / 58,494); the per-breakdown legs match. Example:
  signature `24foEkYF…` (Dec 5 line 162730): Shrine top `sell` quote
  `0.002238065`, PA top `buy` quote `0.000081958`, both token `0.083393`;
  breakdown legs are a buy leg `14.365924` and a sell leg `14.449317`, and each
  leg's quote matches Shrine `userQuoteAmount`/PA quote at the per-swap level.
  Do not collapse this to a single top-level action or amount without retaining
  the breakdown.

## 7. Documentation scope check: RAYDIUM

Shrine's stream notes state that trades on `RAYDIUM`, `RAYDIUM_CLMM`,
`METEORA_DLMM`, `METEORA_DLMM_PRO`, and `METEORA_DAMM_V1`, plus pool creates and
liquidity on the **last four**, are live-only and not in the archive. The
archives match that action-level rule:

- RAYDIUM `buy`/`sell` trades: **0** in both sample hours.
- RAYDIUM `createPool`/`add`/`remove`: present (Dec 5: createPool 7, add 3,
  remove 9; Dec 20: createPool 3, add 111, remove 107).
- No `RAYDIUM_CLMM`, `METEORA_DLMM`, `METEORA_DLMM_PRO`, or `METEORA_DAMM_V1`
  events appear in the archive.

This is an apparent contradiction with the high-level "RAYDIUM live only"
description and with any venue-level exclusion filter; the exact note resolves
it only if scope is encoded per `(protocol, action)`. Stage 2 must exclude
RAYDIUM **trades** and all live-only venues, while allowing RAYDIUM
liquidity/createPool only if the research explicitly needs it.

## 8. Limitations

1. **Two-hour, non-probabilistic sample.** Dec 5 12:00 and Dec 20 12:00 UTC are
   lower-quartile compressed-size hours; findings quantify these hours and
   cannot be extrapolated as a uniform archive error rate without a larger
   sample.
2. **Short retrievable history.** Only 558 contiguous hours from
   `2026/12/03/16` onward are reachable; all earlier index entries return 404
   and August 2026 is absent. This prevents multi-month historical replay from
   Shrine alone.
3. **Live-only venue gap.** PumpAPI contains substantial Raydium/Meteora live
   venues and auxiliary actions absent from Shrine; Shrine is not a replacement.
4. **No chain-RPC confirmation.** Duplicates/reorgs were classified from
   archive contents and provider semantics, not by re-querying Solana
   transactions. The 2 reorg signatures and far burst must be treated as
   unresolved until independently confirmed if exactness matters.
5. **Timestamp semantics.** `localTimestamp` is server observation, not chain
   execution; negative local-vs-chain deltas exist. Do not use it as a fill or
   execution timestamp without an explicit latency model.
6. **ORCA/METEORA unusable as-is for direct execution/price reconstruction.**
   Missing mints, swapped/mis-scaled amounts, action inversions, pool program
   IDs, and METEORA_DBC quoteMint mismatches require quarantine or validated
   normalization.
7. **No profitability conclusion.** This is a data audit only; it says nothing
   about strategy edge, costs, or live authorization.

## 9. Stage 2 recommendation and mandatory adapter gates

### Recommendation

**Conditional Go** for an isolated, read-only Stage 2 Shrine adapter for
historical replay research, subject to the gates below. **No-Go** for:

- replacing or merging Shrine with PumpAPI;
- using Shrine for pre-`2026/12/03/16` or August 2026 periods;
- directly using raw ORCA/METEORA trade amounts/prices/actions/reserves;
- using Shrine RAYDIUM trades or live-only venues;
- using Shrine as the sole source for any live/paper execution or claiming
  Shrine/PumpAPI agreement as independent market observations.

### Mandatory Stage 2 adapter requirements

1. **Scope gate:** restrict replay to the verified contiguous reachable range
   `2026/12/03/16`–`2026/12/26/21` unless a new direct reachability scan proves
   additional hours retrievable; record archive key, file hash, and line number.
2. **Source separation:** preserve provider (`shrine` / `pumpapi`), raw event
   JSON, raw timestamps, and source file identifiers; never merge rows or
   synthesize missing reserves.
3. **Action-level venue scope:** archive-scope trade protocols are PUMPSWAP,
   PUMPFUN, PUMPFUN_MAYHEM, ORCA, METEORA, METEORA_DBC, BONK, STONKFUN. Exclude
   live-only venues/actions; do not use a single venue-name filter for RAYDIUM.
4. **Deduplication policy:** preserve all raw rows; deduplicate only by exact
   canonical payload excluding volatile timestamps when computing coverage;
   never dedupe by `(signature,block,txIndex,pool,mint)` identity alone. Flag
   same-signature different-block reorgs (2 signatures in Dec 5; 0 in Dec 20)
   and retain the later block or mark ambiguous. Handle the Dec 5 far burst
   (1,459 far groups, lines 611321–616827).
5. **Field validation/quarantine:** base58-decode addresses (32 bytes) and
   signatures (64 bytes). Quarantine blank-mint ORCA/METEORA rows whose raw
   labels/UI scales are inconsistent; quarantine ORCA rows whose `pool` is a
   program ID or mismatches PA; require `quoteMint`/`mint` validation for
   METEORA_DBC; never silently normalize swapped/decimal-mismatched amounts.
   If ORCA/METEORA are needed, retain only rows that pass an explicit
   field-consistency gate and label them separately from PumpSwap/PumpFun.
6. **PumpSwap reserves:** require positive event and per-breakdown raw reserve
   pairs; associate each swap via breakdown `ixIndex`/`innerIndex`; use event
   reserves only as the whole-transaction state and breakdown reserves for
   per-swap execution modeling; keep signed virtual reserves and infer the
   orientation field (`virtualQuoteReserves` vs. `virtualTokenReserves`) rather
   than assuming one. Apply WSOL-only quote gate and pre-trade reserve gate on
   `quoteInPoolRaw`.
7. **Migration enrichment:** never use `migrate` alone for quote/opening
   liquidity; join same `(signature, block, txIndex)` `createPool` with
   `pool == toPool` and matching `mint`; use `createPool.quoteMint` and opening
   `quoteInPoolRaw`/`tokensInPoolRaw`; apply WSOL and ≥30 SOL gates (3/4
   non-WSOL migrations fail in samples; 10/19 gate-eligible).
8. **Stream-order timing:** require candidate post-migration BUY to have stream
   line strictly after migration line; separately check chain `block`/`txIndex`
   order and `localTimestamp` delta; do not select a pre-line same-transaction
   BUY via timestamp alone. Preserve both timing fields and report
   reconstruction ambiguity.
9. **PumpSwap amount semantics:** compare per breakdown, not raw top-level line
   counts; retain both `quoteAmountRaw`/`userQuoteAmountRaw` and
   `tokenAmountRaw`/`userTokenAmountRaw`; handle mixed-side multi-breakdown
   netting and opposite top-level action labels explicitly. Keep raw pool-side
   and trader-side fields distinct.
10. **Reconciliation harness:** run the Stage 2 validation against same-hour
    PumpAPI with venue scope separated, excluding PA live-only venues and
    auxiliary actions; require the signature/venue/pool reconciliation gates
    and document residual differences. PumpAPI remains the source for live-only
    venues, not a Shrine patch.

## 10. Reproduction

Script: [`src/historical_research/shrine_stage1.py`](../src/historical_research/shrine_stage1.py)

```bash
# Summarize saved index + direct-reachability scan
.venv/bin/python src/historical_research/shrine_stage1.py coverage \
  --index-json /tmp/opencode/shrine_assessment/index.json \
  --availability-json /tmp/opencode/shrine_assessment/availability.json \
  --out /tmp/opencode/shrine_assessment/coverage_summary.json

# Analyze both verified Shrine hours and same-hour PumpAPI archives
.venv/bin/python src/historical_research/shrine_stage1.py run \
  --shrine-dir /tmp/opencode/shrine_assessment/raw \
  --pumpapi-dir /tmp/opencode/shrine_assessment/pumpapi_remote \
  --hours 2026-12-05_12 2026-12-20_12 \
  --index-json /tmp/opencode/shrine_assessment/index.json \
  --availability-json /tmp/opencode/shrine_assessment/availability.json \
  --out-dir /tmp/opencode/shrine_assessment/final
```

Generated artifacts (outside the repository):
`/tmp/opencode/shrine_assessment/final/stage1_summary.json`,
`shrine_2026-12-05_12.json`, `shrine_2026-12-20_12.json`,
`pumpapi_2026-12-05_12.json`, `pumpapi_2026-12-20_12.json`,
`reconciliation_2026-12-05_12.json`, `reconciliation_2026-12-20_12.json`.
The script is read-only with respect to archives and does not modify any
strategy, optimizer, paper, or live configuration.
