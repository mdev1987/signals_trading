# v8-directentry — entry-impact fallback, rent reclaim, 0.2 SOL stake

Status: **pre-registered 2026-12-13, before the sample is read.** Paper only.
Live trading stays disabled. The `stream_migrate_v8_firstprint05_20261211`
sample is **frozen at 178 closed, +0.9780 SOL, PF 1.98** and is never pooled
with this one.

## 1. Why

`docs/ENTRY_ROUTE_GAP.md` and the live `route_plan` capture show two things:

1. The aggregator buy quote is unreliable on a freshly migrated pump-amm pool:
   for a 0.1 SOL order in a ~67 SOL pool it reports `priceImpact` of
   **median −25 %, p10 −100 %** while the direct pump-amm quote for the same
   size reports **0.11 %**. The `--max-entry-price-impact-pct 25` guard rejects
   on that field, so it dropped **188 candidates against 178 trades** — roughly
   half the sample — on a number that is not real.
2. The stake never used the book: peak concurrency was **2 positions × 0.1 =
   0.20 SOL of 10**, i.e. 2 % capital utilisation.

## 2. The three changes (deliberately bundled; see §5)

| field | from (20261211) | to (directentry) |
| --- | --- | --- |
| `entry_impact_fallback` | absent (guard always drops) | `--entry-impact-fallback` |
| `live_reclaim_ata_rent` | off | `--live-reclaim-ata-rent` |
| `notional_sol` | 0.1 | **0.2** |

**`entry_impact_fallback`.** When the aggregator buy route reports an unusable
impact (missing, or ≤ −ceiling) but the direct pump-amm pool quote for the same
size is inside the ceiling, keep the candidate instead of dropping it and mark
the row `entry_impact_fallback: true`. The price-gap guard still applies. Every
other rule — 0.5 SOL first print, 150 ms deadline, 30 s horizon, pump-amm only —
is identical to v8. Paper only: the live path has no direct-pool router, so
`--entry-impact-fallback` is refused with `--mode live`.

**`live_reclaim_ata_rent`.** Closes the empty token account after an exit and
returns its 0.00203928 SOL. A no-op in paper; it exists so the live path does
not lock 2.04 %/position, which on the 178-trade sample is 0.363 SOL.

**`notional_sol 0.2`.** Double the stake. PnL is linear in size and the book was
idle; the tail is the risk (see §4).

## 3. What is NOT changed

Entries beyond the fallback, the 0.5 SOL first-print gate, the 30 s horizon,
the pool set, the fee, `max_open 10`, and the exit rule are untouched. No stop,
no trailing, no new signal.

## 4. Frozen parameters and decision rule

| item | value |
| --- | --- |
| run dir | `output/paper/stream_migrate_v8_directentry_20261213` |
| starting SOL | 10.0 |
| stake | 0.2 SOL |
| cost model | 1.25 %/side |
| checkpoint | **300 closed** (minimum) |
| promotion | PnL > 0, PF ≥ 1.20, `crash60` ≤ 2.5 %, no forced closes |

Also record, for the fallback specifically: the share of entries that used the
fallback, and the fallback cohort's own mean return and PF. If the fallback
cohort is worse than the guarded cohort, the fallback is dropped even if total
PnL is positive — the guard exists to protect the tail, and this variant tests
whether it was protecting against a phantom.

## 5. Honest caveats

* **Three changes in one sample is a deviation** from the one-change-per-variant
  rule. It is deliberate: the fallback and the stake are the two levers the
  178-trade sample identified, and rent reclaim is a live-path fix with no paper
  effect. Attribution is therefore confounded, and the promotion bar in §4 is
  applied to the bundle, not to each lever. A future variant isolates whichever
  one looks responsible.
* **The fallback is unscreened on the archive.** It accepts candidates the guard
  rejected; some may be genuinely bad routes. That is the risk this sample
  measures.
* **The symmetric risk is the tail at 5×.** 8 of 178 trades ended ≤ −40 %; at
  0.5 SOL that is −0.20 SOL each. `max_open 10` caps exposure at 5 SOL.

## 6. Reproduce

```bash
env PYTHONPATH=src .venv/bin/python src/stream_migrate_lane.py \
  --run-dir output/paper/stream_migrate_v8_directentry_20261213 --starting-sol 10 \
  --min-liquidity-sol 30 --allowed-pools pump-amm \
  --horizon-s 30 --freshness-ms 60000 \
  --entry-window-ms 5000 --entry-deadline-ms 150 \
  --min-notional-sol 0.01 --min-first-print-sol 0.5 \
  --notional-sol 0.2 --fee 0.0125 --max-open 10 \
  --cabalspy-sample 0 --record-min-liquidity-sol 0 \
  --quote-checks --entry-quote-required \
  --quote-slippage-bps 50 --quote-max-slippage-bps 1000 \
  --max-entry-price-impact-pct 25 --max-entry-price-gap 3 \
  --entry-impact-fallback --live-reclaim-ata-rent --notify
```

## 7. Interim observation (2026-12-14, not a decision)

Read at **187 closed**, before the 300-close checkpoint. The rules above are
unchanged; this is recorded so the number is not re-derived later.

| metric | value |
| --- | --- |
| closed / balance | 187 / 11.6468 SOL (+1.6468) |
| PF / win rate | 1.91 / 49.7 % (the frozen 0.1 sample was PF 1.99 / 72.1 %) |
| mean / median gross return | +7.05 % / +2.29 % |
| max realised drawdown | 0.4720 SOL (peak 2.1045 at close 118) |
| peak-to-now give-back | −0.4576 SOL over 68 closes |
| fallback share | **128 / 187 (68 %)** reconstructed from `quotes.jsonl` |
| fallback cohort | n=128, +0.988 SOL, PF 1.65, 43.8 % net winners |
| guarded cohort | n=59, +0.659 SOL, PF 3.26, 62.7 % net winners |

Two observations, both consistent with the contract rather than a defect:

1. The profit is tail-driven. Six trades produced 0.93 SOL, 57 % of the sample.
   After the peak the largest winner was 0.135 SOL, so the equity curve went
   flat and then down while the losses kept arriving — the 2.10 → 1.65 leg is
   a quiet tail plus three ≤ −65 % marks, not a broken rule.
2. The give-back is fallback-dominated: in the 68-close window after the peak
   the fallback cohort lost 0.565 SOL and the guarded cohort made 0.108.
   That is the comparison §4 asks for, and it is the first evidence that the
   fallback cohort is the *volatile* half: it supplied 1.553 SOL before the
   peak and gave back 0.565 after. With n=128 and PF 1.65 the fallback's own
   edge is still unproven, so the decision waits for 300 closes.

### Correction (same day): the sharper cut is the quote attempt, not the impact

The paragraph above reads the give-back through the fallback cohort. The
cleaner split is whether the **first buy quote was ready**:

| entry | n | PnL | mean/trade | net winners | PF |
| --- | ---: | ---: | ---: | ---: | ---: |
| first attempt ok | 132 | +1.917 | +0.0146 | 67.2 % | 2.54 |
| needed a retry | 57 | −0.300 | −0.0053 | 8.8 % | 0.48 |

Every first attempt that failed did so with `quote_not_ready` ("not a valid
token mint"); the retry succeeded ~650 ms later. Those 57 entries are bad: their
30 s paths are flat (median gross +0.4 % vs +8.7 % for first-attempt entries),
which after a 2.5 % round trip is a loss, and the loss is not two outliers —
without the two +71 % winners the cohort is **−0.57 SOL**.

Three things stop this being a conclusion today:

* **Confounded with the fallback.** 55 of the 57 retries also sit in the
  fallback cohort, so "the first quote was missing" and "admitted without a
  real aggregator route" cannot be separated inside this sample.
* **Inverted in the other sample.** The frozen 0.1 sample is the only clean
  look at unindexed mints that still passed the v3 guard: only 4 traded, and
  all 4 won (+0.103 SOL). n=4 cannot outweigh 57, but the gate would have
  removed a population that was once profitable.
* **Not a fill-price effect.** The retry quote's direct pool spot is a median
  −0.18 % from the print, so the paper entry is not materially optimistic;
  these mints simply do not move after the window. The cause — move already
  spent, or no buyers — is not in the trade log.

The fallback/guarded comparison itself carries no signal once conditioned on
the retry flag: fallback vs guarded is −0.0035 ± 0.006 SOL/trade (t ≈ −0.6),
and within first-attempt-only entries the fallback half is *better*
(+0.0172 vs +0.0114). **Do not build a variant on `priceImpact`.** The gate
worth testing is the missing first quote: it is pre-registered separately in
`docs/FIRSTQUOTE_PREREGISTRATION.md`, and nothing in this sample changes.
