# v8 addendum — first-print size is regime-dependent (2026-12-06, after start)

**This is not a change to the pre-registration.** The rule in
[`V8_FIRST_PRINT_PREREGISTRATION.md`](V8_FIRST_PRINT_PREREGISTRATION.md) is
unchanged: `--min-first-print-sol 0.5`, 30 s exit, 300-trade behavioural
checkpoint. This file records an observation made **after** the first v8 trade
and what it means for how the checkpoint must be read. It is written here
rather than edited into the pre-registration because that document is frozen.

## What was observed in the first 4.5 h live (app 51)

```
9 closed · 0 open · +0.0842 SOL · 9/9 wins · returns +8.2 % to +20.2 %
first_print_too_small = 20 of 29 first prints (~69 %)
no live first print reached 5 SOL; the largest accepted was 2.0 SOL
all 9 trade rows carry entry_notional_sol, minimum 0.50
```

Against the development set, where **50 % of fast entries have a first print
>= 10 SOL**, that looked impossible. It is not a feed or unit bug:

- the study's notional rule and the lane's `canonical_notional_sol` agree
  byte-for-byte on replay lines (checked on 719,793 prints with both
  `quoteAmount` and `tokenAmount`: `tokenAmount × priceSol / quoteAmount` has
  median 1.0000);
- the 141 SOL and 4,992 SOL first prints in the study are real
  `quoteAmount` values in the raw replay (checked against
  `2026-11-18/00.jsonl.zst`).

## The real explanation: the distribution has been shrinking all along

Share of fast entries (`delay <= 150 ms`) whose first print is >= 10 SOL:

| day | n | >= 10 SOL | >= 0.5 SOL |
|---|---:|---:|---:|
| 08-09 | 503 | 54.7 % | 83.5 % |
| 10-03 | 775 | 57.0 % | 80.8 % |
| 10-05 | 723 | 50.5 % | 67.5 % |
| 11-08 | 229 | 79.5 % | 83.8 % |
| 11-09 | 186 | 84.9 % | 87.1 % |
| 11-18 | 290 | 40.0 % | 59.7 % |
| 11-19 | 300 | 39.0 % | 64.3 % |
| 11-20 | 249 | 22.9 % | 54.2 % |
| 11-21 | 248 | 26.2 % | 47.2 % |
| 11-22 | 185 | 25.4 % | 60.0 % |

The median fast first print fell from ~80 SOL in early October to **0.50 SOL on
11-20…11-22**. The absolute 0.5 SOL threshold therefore means something
different in each regime: in October it kept ~75 % of entries and cut almost
nothing; in the current regime it sits **at the median** and cuts half.

## Does the gate still hold in the recent regime?

Yes, and more strongly than in the pooled development set. Fast entries,
pump-amm, 30 s, 1.25 %/side, 0.1 SOL:

| window | rule | n | PnL SOL | PF | crash ≤ −60 % |
|---|---|---:|---:|---:|---:|
| 11-20…11-22 | all | 682 | +1.15 | 1.25 | 2.35 % |
| | **≥ 0.5** | 363 | **+1.97** | **2.18** | **1.38 %** |
| | < 0.5 | 319 | −0.82 | 0.73 | 3.45 % |
| 11-18…11-22 | all | 1,272 | +6.36 | 1.72 | 2.12 % |
| | **≥ 0.5** | 729 | +6.24 | **2.59** | **1.23 %** |
| | < 0.5 | 543 | +0.12 | 1.02 | 3.31 % |

On the three most recent development days the 0.5 cut **is** the median, and it
separates PF 2.18 from 0.73 with half the crash rate. That is the best available
support for the rule, and it is closer to the live regime than the pooled table
in the pre-registration.

## What this does and does not change

It does **not** change the rule, the sample, or the checkpoint thresholds. It
changes what the checkpoint must report:

1. **Report the live first-print distribution** (it is now on every trade row).
   If the live median is near 0.5, the gate is doing what the recent-regime
   table says. If the live median drifts far from 0.5, the absolute threshold is
   mis-placed and the 300-trade read must say so rather than blame the strategy.
2. **Compare the crash rate to the contemporaneous ungated rate**, not to the
   pooled 2.90 %. In the recent regime the ungated rate is 2.35 %, so the
   pre-registered `<= 2.0 %` bar is a genuine improvement, not a formality.
3. **Do not retune the threshold on the v8 sample.** A different cut is a new
   pre-registration on new days.
4. The falsification rule stands: crash rate > 2.5 % at 300 trades means stop.

## Known limitation, stated plainly

A fixed SOL threshold cannot be regime-proof. The evidence says a *relative*
cut (e.g. "below the trailing median first print") tracks the regime better than
an absolute one, but that is a different rule and needs its own pre-registration
and its own days. v8 tests the absolute 0.5 cut only.
