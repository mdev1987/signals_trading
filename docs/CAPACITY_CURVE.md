# Capacity curve — how much size the recorded pools can absorb

`src/capacity_curve.py` answers a sizing question from data the lane already
has, without a second feed, a second app or a live order: every entry and exit
quote row in `quotes.jsonl` carries the pump-amm reserve snapshot the route
priced against (`direct.token_reserve`, `quote_reserve`, `fee_rate`). Those two
snapshots per trade are enough to re-price the same migration at any notional.

```bash
env PYTHONPATH=src .venv/bin/python src/capacity_curve.py \
    --run-dir output/paper/stream_migrate_v8_directentry_20261213
```

`--sizes 0.05,0.1,...`, `--target-impact-pct 1.0`, `--json`, `--md FILE`.
Read-only: it never writes into the run directory and never quotes anything.

## What the columns mean

| column | meaning |
| --- | --- |
| entry impact | one-way constant-product impact of a buy of that size into the entry reserves, fees excluded from the percentage |
| exit impact | impact of selling the tokens that buy returned into the **exit** reserves (usually the thinner side) |
| round trip med/mean | `proceeds / size − 1` through both snapshots, both AMM fees and both impacts inside |
| over target | share of trades whose entry impact exceeds `--target-impact-pct` |
| capacity | the size whose entry impact equals the target (bisection per trade), summarised across trades |

**The round trip is not the trade's expected return.** It is the same trade's
observed price move plus the execution cost at that size. The *difference*
between round trip at size `S` and the book's fee-only model is the part that
sizing changes; read the impact columns for depth and the round-trip columns
only as "what the route paid at this size on these trades". A handful of
migrations with very thin exit pools dominate the mean, so read the median and
p90, not the mean.

## Measured on 2026-12-14

The lane sample on 2026-12-14: **220 closed trades → 219 paired reserve
snapshots** (one trade's quote pair failed; the script takes the first entry
and first exit per `(mint, entry_ts)`).

| size SOL | entry impact med | entry p90 | exit impact med | round trip med | round trip mean | over 1 % |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 0.05 | 0.05 % | 0.06 % | 0.05 % | +0.32 % | +2.06 % | 0 % |
| 0.1 | 0.11 % | 0.11 % | 0.10 % | +0.21 % | +1.97 % | 0 % |
| **0.2** | **0.21 %** | **0.23 %** | **0.21 %** | **−0.01 %** | **+1.78 %** | **0 %** |
| 0.4 | 0.43 % | 0.46 % | 0.42 % | −0.45 % | +1.41 % | 0 % |
| 0.8 | 0.86 % | 0.92 % | 0.83 % | −0.97 % | +0.68 % | 1 % |
| 1.6 | 1.71 % | 1.84 % | 1.62 % | −1.23 % | −0.75 % | 78 % |
| 3.2 | 3.42 % | 3.67 % | 3.15 % | −2.20 % | −3.47 % | 83 % |

Entry capacity at 1 % one-way impact: **median 0.94 SOL**, p10 **0.87 SOL**;
**0 %** of the sample has less than 0.2 SOL of depth.

Reading:

- 0.2 SOL costs about **0.21 % per side**, 0.4 % round trip, at the median
  migration. That is a quarter of the 1.25 %/side fee model and it is *inside*
  the Jupiter quote the shadow PnL uses (`QUOTE_PNL.md`), not an extra charge.
- The depth is remarkably uniform (p10 0.87 / median 0.94 SOL capacity): this
  lane's floor (`liq ≥ 30 SOL`) admits fairly consistent pools, and the sample
  does not contain the very thin pools that would make size dangerous.
- 1.6 SOL is where the median trade crosses the 1 % one-way bar (78 % of trades
  over). Between 0.4 and 0.8 SOL one-way impact is still under 1 %.
  **This does not license a size increase**: the sample's edge is thin, the
  first-print gate and the retry cohort are still being evaluated, and capacity
  is about depth, not about whether the trade makes money. Any size change is a
  new pre-registration in a new run directory.

## Caveats

- The reserve snapshot is the one the **route** priced from, taken at the quote
  timestamp. On a fast-moving mint the true reserves at fill time differ; this
  is the same limitation as the quote-vs-fill residual in
  [`QUOTE_PNL.md`](QUOTE_PNL.md).
- The exit snapshot is ~120 ms after the deadline and already contains the
  price move, so the exit-impact column is the sell side of the observed trade,
  not a hypothetical same-instant round trip.
- A capacity number is per trade. It does not account for the same pool being
  hit by several migrations, or for the lane's `max_open`.
