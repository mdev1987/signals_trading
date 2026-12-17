# Historical pool-locked re-mark — full Dec 13–16 coverage

Status: **historical re-mark only, read-only, replay sensitivity.** Run
2026-12-17 against the frozen parent `stream_migrate_v8_directentry_20261213`
trade file (606 closes) and all 72 hourly PumpAPI replay files covering
2026-12-13 15:00 UTC through 2026-12-16 14:00 UTC, streamed one hour at a time
with `--fetch` (the 12 previously downloaded hours were reused from
`/home/mdev/replay_dec`). No run directory was modified; the active
`stream_migrate_v8_nocap_20261216` lane was untouched and live trading stayed
off.

## Method

`src/pool_locked_remark.py` re-marks each trade using only the selected
migration pool:

1. stream each required replay hour through `curl | zstd | grep -F` for the
   target mints, failing closed if the download, decompression or grep pipeline
   fails (exit 1 from grep means no matching event, not a fetch failure);
2. find the `migrate` event matching the trade's exact `(mint, trigger_ts)`;
3. fail closed when the migration has no `poolId`;
4. require the trade's accepted entry print (`entry_ts`, `entry_px`) to come
   from that selected pool;
5. collect only prints for the selected pool from entry to `exit_ts`, apply the
   lane freshness rule (`60 s`) and fee convention (1.25 %/side) with the 0.2
   SOL stake;
6. count foreign-pool and unknown-pool prints in the holding window;
7. also compute the unfiltered replay exit so extraction mismatches against the
   recorded trade row are visible rather than hidden.

## Results

| item | value |
|---|---:|
| parent trades | 606 |
| replay hours streamed / total hours needed | 72 |
| `pool_locked` trades | **606 (100 %)** |
| `missing_migration_event` / `missing_migration_pool_id` | 0 / 0 |
| foreign or unknown entry prints | 0 |
| locked prints used | 143,370 |
| trades with foreign prints in holding window | 38 |
| foreign prints in holding windows | 2,228 (max 479 in one trade) |
| unknown-pool prints | 0 |
| locked PnL, 606 trades | **+3.05615 SOL** |
| recorded PnL, same 606 trades | +3.05542 SOL |
| difference | +0.00073 SOL |
| locked PF / win / median return | 1.528 / 51.0 % / +2.84 % |

Pool filtering changed the marked exit price on only **2 of 606 trades**: those
were cases where a foreign-pool print set the unfiltered last print and the
selected-pool print was slightly different (`BA5U5bEE...pump` and
`DX4ZpaDV...pump`; total PnL difference +0.00138 SOL). The other 604 trades have
the same selected-pool and recorded exit price.

Separately, **4 of 606 trades** are reported with
`validation_matches_recorded_exit: false`: the current replay extraction's
unfiltered exit differs slightly from the recorded parent row (which also
matches the locked exit on those 4 rows). The total PnL difference from those
extraction differences is −0.00065 SOL. They are counted as
`validation_mismatches: 4`, not silently blended with the 2 pool-filtering
differences.

## Interpretation and limits

* The frozen parent's 606-trade PnL is **already effectively pool-locked**:
  despite 2,228 foreign prints in 38 holding windows, only 2 exit marks moved
  because of pool filtering (+0.0014 SOL), and the net difference including the
  4 tiny extraction mismatches is +0.0007 SOL. Pool contamination in the parent
  marks is therefore not a material explanation for its PnL, and the parent
  result can be described as pool-locked with this 2-trade caveat.
* This is not an executable PnL result and not a strategy change. It is a
  historical provenance check, with the lane's flat 1.25 %/side paper overlay;
  it does not include Jupiter routing, failed transactions, priority fees,
  slippage or ATA rent.
* Quote and fee provenance is a separate issue: the parent `direct` / route
  comparisons still need the fee-tier and snapshot classification in
  [`FEE_QUOTE_RECONCILIATION.md`](FEE_QUOTE_RECONCILIATION.md).
* The 72-hour replay sensitivity and pool-locked stop/ratchet reruns are in
  [`POOL_LATENCY_REPLAY.md`](POOL_LATENCY_REPLAY.md).
