# Debot token snapshots (measurement only)

Status: **measurement infrastructure, added 2026-12-01.** Report-only. It does
not change any gate, threshold, entry, exit, sizing or bot behaviour, and its
data is never pooled with a lane sample.

## Why

Stage A measures whether a position is sellable *at the entry decision*. This
capture records an independent market view of the same token at the same
moment, so a later report can ask whether Debot's fields (liquidity, holders,
top-10 concentration, dev position, buy/sell imbalance, volume) separate the
catastrophic tail from the rest.

It is hypothesis-generating. The V2 sample already showed that entry-time
exitability is ~99 % for catastrophes, so the prior on any entry-time feature
is weak. This exists to test that prior honestly, not to justify a filter.

## What was verified before building (2026-12-01)

| endpoint | result |
| --- | --- |
| `/api/dashboard/token/detail?chain=solana&token=<mint>` | works for real Stage A mints. Example: `HUMBLO` liquidity 98,865 USD; two later-collapsed mints returned 0.0015 and 0.00004 USD |
| `/api/community/signal/channel/activity/rank` (1m/5m) | **0 of 156** Stage A mints appear. `1m` and `5m` return the same token set, order and `activity_score`; only the market window changes. 73 % of the top 200 have zero swaps in 5 m |
| `/api/community/signal/channel/heatmap` | **0 of 156** Stage A mints appear |
| `/api/dt_trading/all_gas` | EVM only; the `solana` entry is `legacy` with `normal = null`. Not used |

The rank and heatmap feeds are therefore **inspection data, not joinable
features**. Only the per-token detail endpoint covers the scanner universe.

Debot's own market row can be stale. In the first live capture the row was
**257 s old** at a 0.9 s capture lag. Every record stores
`metrics_update_ts` (liquidity/holders source) and `pair_update_ts` (price
source) so staleness is visible, and the report prints `api_age_ms`.

`api_age_ms` is `captured_at_ms - update_time`. It has been observed
**negative** (first live entry: **-177 s**), which means Debot's clock/timestamp
is ahead of ours. Treat a negative value as a clock-skew indicator, not as
proof that the row is fresh; the raw timestamps are in the record so the
comparison can be redone.

Field caveats observed in the first 163 captures:

- For a token younger than a window, Debot returns the same `percent` for 1m,
  5m, 1h and 24h (observed identical to full precision). They are one feature,
  not four.
- `top10_position` is `0` and `top10_holders` empty for most fresh launches, so
  concentration carries no information at entry in this sample.
- `is_mint_abandoned` is a constant `-1`/`1` here; it is excluded from the
  report's flag comparison because a constant renders as a misleading 100 %.

## Point-in-time rules

- Append-only JSONL, one record per attempt; a failure is an `error` record,
  never a silent skip.
- Every record carries `captured_at_ms`, and for an entry `entry_ts_ms`,
  `signal_ts_ms` and `lag_ms`.
- `pit` is true only when `lag_ms <= --pit-max-lag-ms` (default 60 s).
- Late entries are **skipped** by default. `--include-late` captures them with
  `pit: false`; they are excluded from every feature comparison.
- Dedupe by mint: the first snapshot wins, so a restart cannot overwrite a PIT
  observation with a later one.
- Percentages are stored as fractions (`0.23` = `+23 %`), matching the
  repository's `return_pct` convention.
- No credentials are read or written. Nothing is signed or broadcast.

## Usage

```bash
# snapshot specific mints
env PYTHONPATH=src .venv/bin/python src/debot_snapshot.py \
  --mint <mint> --out output/debot

# follow a live paper run: each new entry snapshotted within ~2 s
env PYTHONPATH=src .venv/bin/python src/debot_snapshot.py \
  --run-dir output/paper/live_YYYYMMDD_HHMMSS --follow --out output/debot

# community feeds, inspection only (not joinable)
env PYTHONPATH=src .venv/bin/python src/debot_snapshot.py --rank --limit 200
env PYTHONPATH=src .venv/bin/python src/debot_snapshot.py --heatmap

# descriptive report
env PYTHONPATH=src .venv/bin/python src/debot_snapshot_report.py \
  --run-dir output/paper/live_YYYYMMDD_HHMMSS \
  --snapshots output/debot/snapshots.jsonl \
  --md /tmp/opencode/debot_report.md \
  --json /tmp/opencode/debot_report.json
```

A one-shot `--run-dir` run cannot create PIT data for entries that already
happened; those are skipped unless `--include-late` marks them non-PIT.

## Reading rule

Do not interpret a feature comparison until there are **at least 100 PIT closed
trades**, with at least 10 per group. The report prints counts and medians and
marks small groups `sufficient: false`; it computes no p-values and makes no
claim. Any candidate that survives is a **new pre-registration on a fresh
sample**, not a change to a running lane.

## What this does not do

- It does not gate, veto, reorder or size an entry or exit.
- It does not touch `execution_simulator.py`, the frozen lane, Stage A or Stage B.
- It does not write to a strategy database or recovery snapshot.
- It does not treat a quote, a rank score or `max_price_gain` as a fill or a
  return. `max_price_gain` is peak-after-first-signal and is look-ahead.
- It does not rely on the endpoints being stable: they are undocumented and
  unauthenticated, so a failure is recorded and the lane keeps running.
