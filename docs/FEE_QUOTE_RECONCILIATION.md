# Fee and quote reconciliation — what each number measures

Status: **read-only reconciliation, written 2026-12-17.** Nothing here changes a
lane, a cost constant, a gate, a frozen result or `LIVE_TRADING_ENABLED=0`. The
1.25 %/side paper overlay stays as it is; it is a buffer, not a measured fee.

Four earlier documents and two report lines use different cohorts and different
definitions. Reading any two of them as the same number is the error this note
removes.

## 1. The four quote / PnL numbers are not interchangeable

`src/fee_quote_reconcile.py` computes each one separately from the parent
`stream_migrate_v8_directentry_20261213` run (606 closes; first 300 as frozen in
`V8_DIRECTENTRY_CHECKPOINT_300.md`):

| estimator | what it marks | what fees/costs it contains | all 606 | first 300 |
|---|---|---:|---:|---:|
| `trades.jsonl pnl_sol` | feed entry print → feed exit print | flat **1.25 %/side overlay** on top of prints; no measured pool fee, impact, priority or rent | **+3.0554 SOL** (PF 1.53) | **+1.9688 SOL** (PF 1.66) |
| `quotes.jsonl quote_pnl_sol` | entry quote tokens → exit quote `out_amount` | AMM pool fee and both price impacts **already inside** the quote amounts; **no second fee** is subtracted | **+26.1257 SOL** (PF 5.99) | **+13.0712 SOL** (PF 5.86) |
| hybrid feed-entry / Jupiter-exit | feed entry print → exit quote `price_sol` | exit quote already nets sell fees/impact; **only the entry side** gets the 1.25 % paper overlay | **+2.8317 SOL** (PF 1.49) | **+1.8701 SOL** (PF 1.63) |
| direct reserve component | direct snapshot constant-product buy + sell at 0.2 SOL | pool fee + price impact only; **no** platform fee, route, priority, slippage, or wallet debit | 605 rows, mean return −2.46 % | — |

Read each label literally:

* The **+13.1 SOL** first-300 read is the both-quotes shadow, not a fill and not
  an arbitrage. It starts from the entry quote's token amount, which priced the
  entry well below the feed print on a different moment and often a different
  route. `src/fee_quote_reconcile.py` reproduces the exact checkpoint value
  (+13.0712, rounded to +13.1).
* The **+1.8701 SOL** first-300 read keeps the paper entry at the feed print and
  marks the exit at the Jupiter exit quote. Because the exit quote output
  already nets the sell fee and price impact, only the **entry side** receives
  the paper overlay: `N × ((exit_quote_px / entry_px) × (1 − f_entry) − 1)`.
  It is still a hybrid read, not an executable PnL result. The earlier
  `+1.3005 / +1.1062 SOL` hybrid figures applied the paper overlay to both
  sides of a sell quote that was already net, double-counting exit cost; they
  are superseded by `+2.8317 / +1.8701 SOL` and must not be used.
* The **+1.9688 / +3.0554 SOL** fee-mark ledger is the paper PnL: feed marks with
  a flat 1.25 %/side overlay. It is not a quote-marked result.
* Both quote-based estimators already include route fees and impact in their
  output amounts/prices. Subtracting 1.25 % again from `quote_pnl_sol` or from
  the exit-price side of the hybrid would double-count exit cost. The flat
  fee overlay belongs only to feed-print marks (and to the feed-entry side of
  the hybrid).

The joint decimal coefficients confirm the definitions: `pnl_sol` matches
`0.2 × ((1 + return_pct) × 0.9875 / 1.0125 − 1)` on every trade;
`quote_pnl_sol` matches `out_amount / 1e9 − notional` on every recorded row and
is reconstructed from `out_amount` for the 215 older rows that predate the
field. The hybrid matches `0.2 × ((exit_quote_px / entry_px) × 0.9875 − 1)` per
row.

## 2. Why the fee documents disagree

The conflict is real and comes from **different cohorts and different cost
components**, not from one document being a rounding error:

| source | cohort | measurement | what it actually establishes |
|---|---|---|---|
| `docs/EXECUTION_FEE_AUDIT.md` | 1 hour on 2026-11-20, 3,157 unique `pump-amm` pools | modal `poolFeeRate` per pool | modal 1.25 % = 1,387 pools; 0.30 % = 878; 1.20 % = 240; 0.55 % = 158; 48 other values on 494 pools. **Mixed tiers across pools**, not one constant. Also separates `feeBps` 10 (platform, inside `outAmount`) from the overlay. |
| `docs/POOL_FEE_MEASUREMENT.md` | 2026-11-29 guard-lane cohort, 339/344 mints, 1 missing hour | reserve deltas on actual swaps | 338/339 pools labelled 0.30 %/side, 1 at 1.20 %; measured median 0.2999 %/side; 337/339 within 0.10 pp of label; median 0.3000 % pooled over 298,437 swaps. **Pool component on that cohort**, with `feeBps` 10 bps platform separately. |
| `docs/EXECUTION_COST_SPIKE.md` | 37-trade stopped v8 firstprint05 sample, 2026-12-11 | explicit cost estimate | used a **0.30 %/side pool assumption** from `POOL_FEE_MEASUREMENT.md`, plus 0.10 % platform + 0.148 % impact = 0.547 %/side, plus 0.034 % fixed and 2.039 % ATA rent. The 0.30 % input was a cohort assumption carried across, not measured on those 37 pools. |
| `docs/QUOTE_PNL.md` | exit-quote shadow vs paper mark on 215 closes (2026-12-14) | quote round trip vs feed mark | median quote − mark ≈ −0.0020 SOL/trade; mean dominated by stale marks; quotes fetched 120 ms after deadline, not fills. |

### Published pump.fun tiers close the gap

Pump.fun's published fee schedule for these pools is tiered:

| pool type / market cap | pool fee per side |
|---|---:|
| canonical SOL-quoted pool, mcap **below 420 SOL** | **1.25 %** |
| canonical SOL-quoted pool, mcap **420–1,470 SOL** | **1.20 %** |
| non-canonical pool | **0.30 %** |

`EXECUTION_FEE_AUDIT.md` saw all three because it sampled **all** pump-amm
pools; `POOL_FEE_MEASUREMENT.md` sampled a later cohort that was predominantly
in the 0.30 % tier; `EXECUTION_COST_SPIKE.md` assumed 0.30 % even though v8
selects canonical SOL-quoted `pump-amm` pools. The tier split on the 606-trade
parent is:

| tier (`mcap_sol` on trade row) | n |
|---|---:|
| canonical `< 420 SOL` | 490 |
| canonical `420–1,470 SOL` | 116 |
| `>= 1,470 SOL` | 0 |

So on the project's main v8 cohort the published pool fee is expected to be
1.25 % or 1.20 %/side, **not** 0.30 %. The 12-hour Dec 13–16 replay migrations
show the same `poolFeeRate` labels (`0.0125` and `0.012`) for canonical
`pump-amm`, alongside non-pump pools at 0.001 and occasional non-tier values
that must be classified rather than averaged.

## 3. What reserve deltas do and do not measure

The reserve-delta formula in `src/pool_fee_audit.py` recovers **only the pool
fee** embedded in a swap against the pool's constant-product reserves:

* buy: `T0 = t × Q / (q + Q)`, `fee = 1 − T / T0`
* sell: `Q0 = q × T / (t + T)`, `fee = 1 − Q / Q0`

It cannot see the Jupiter platform fee (inside a routed `outAmount`), aggregator
routing spread, transaction priority/tip/signature fees, ATA rent, or the
difference between the quoted size and the actual wallet debit. It also skips
multi-hop/aggregate trades instead of guessing. Therefore a 0.30 % reserve-delta
measurement is a true pool component for that cohort, but it is **not** the
all-in cost and does not generalise across tiers.

The direct snapshot round-trip in `src/fee_quote_reconcile.py` uses the same
constant-product model and is reported as the **reserve component** only. On the
parent run its mean is about −2.46 % return, but 305/605 historical direct rows
come from a snapshot keyed by mint that could be a foreign pool; it is a
provenance diagnostic, not an executable result.

## 4. Why historical quote fees cannot be treated as final

The parent `directentry` run predates pool-locked capture. Its `direct` block
stores `fee_rate` = `solRouteFeeRate` and a snapshot keyed only by mint, so a
snapshot can be overwritten by a different pool for the same mint. The observed
`fee_rate` distribution on its 606 round trips is therefore contaminated:
0.012 (381), 0.003 (64), 0.0125 (61), 0.0115 (38), 1 missing, and a long tail;
only 138/606 match the published mcap tier within 0.05 pp (467 mismatch, 1
unknown). That mismatch is a **provenance failure**, not evidence that those
pools charged the odd rates.

The new lane code fixes the provenance path:

* `poolId` and `poolFeeRate` are captured on the migration and stored on
  `PendingEntry`, `Position` and the trade row (`migration_pool_id`,
  `migration_pool_fee_rate`);
* the accepted entry print records `entry_pool_id` / `entry_pool_locked`;
* `direct.pool_fee_rate` is recorded beside `fee_rate`;
* shadow pool-locked marks and `direct_locked` / `route_locked` quote blocks
  only accept prints/snapshots matching the selected pool ID, and persist
  foreign/unknown print counts.

`src/fee_quote_reconcile.py` classifies each trade by selected pool, pool type,
mcap tier, observed tier label, every route-plan hop (`route_plan[].amm` vs
selected pool) and direct-snapshot pool (`direct.pool_id` vs selected pool), and
reports any foreign/unknown counts. A missing or non-`pump-amm` venue is
classified `unknown_venue` / `pool_unknown`, never automatically assigned
PumpSwap's 0.30 % non-canonical tier; only an explicit `non_canonical` pool type
gets that tier. Multi-hop routes report every hop's label and AMM, and a route
that touches the selected pool among other venues is separated from a
selected-pool-only route. Route-plan labels on the parent include `Pump.fun AMM`
(562), `DFlow JIT Router` (34), `OKX DEX Router` (8) and `Pump.fun` (2), all
single-hop on this cohort; a route can therefore be a different venue than the
selected pool and cannot be assumed to charge the selected pool's fee tier.

## 5. Required cost classification before any cost is called final

For any future cohort — especially a live canary — record and reconcile, in
this order:

1. the selected migration **pool ID** and pool type (`pump-amm` canonical vs
   non-canonical);
2. `poolFeeRate` and `solRouteFeeRate` **as separate fields**, plus mcap tier at
   entry;
3. the route plan (`router`, `route_plan[].amm`, label, bps) against the
   selected pool;
4. pool-locked prints/marks and snapshots; reject foreign/unknown pool rows
   rather than mixing them;
5. actual **transaction balance movements** (wallet SOL debit/credit, token
   delta, priority/tip/signature, ATA rent/refund) on both legs before treating
   an all-in cost as measured.

Until step 5 exists, label cost as a scenario: the paper 1.25 %/side overlay is
a conservative buffer on feed marks; the quote round trip is a both-quotes
shadow; the reserve model is the pool component only.

## 6. Reproduce

```bash
env PYTHONPATH=src .venv/bin/python src/fee_quote_reconcile.py \
    --run-dir output/paper/stream_migrate_v8_directentry_20261213

env PYTHONPATH=src .venv/bin/python src/fee_quote_reconcile.py \
    --run-dir output/paper/stream_migrate_v8_directentry_20261213 \
    --first 300 --json
```

On the local export of that run, `--first 300` prints feed mark +1.9688 SOL,
both-quotes shadow +13.0712 SOL and corrected hybrid +1.8701 SOL; all 606 closes
give feed +3.0554 SOL, both-quotes +26.1257 SOL and corrected hybrid +2.8317
SOL. The old +1.1062 SOL hybrid figure in `V8_DIRECTENTRY_CHECKPOINT_300.md`
used the double-counting symmetric formula and is superseded.
