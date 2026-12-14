# v8-directentry — 300-trade checkpoint

Status: **read 2026-12-14 23:31 UTC at 300 closed trades**, from
`output/paper/stream_migrate_v8_directentry_20261213`. The lane was not stopped,
nothing was changed, and the checkpoint uses the **first 300 closes**; later
trades are a separate continuation and are not part of this read. This is not a
new pre-registration: the contract is
[`DIRECTENTRY_PREREGISTRATION.md`](DIRECTENTRY_PREREGISTRATION.md) §4, applied
to the frozen v8 rules.

The bundle passes its deployment bar and **continues**. That is a keep/stop
answer, not an edge verdict: at 300 closes the 95 % CI on the mean is about
±1.1 %/trade, so the edge read is the ~1,184-trade one. No live trading, no size
change, no gate or exit retune follows from this document.

## Monitor output (unchanged)

```
== stream_migrate_v8_directentry_20261213 ==
closed 300  open 1  pnl +1.9688 SOL  PF 1.66  win 56.0%  median +4.3%  t +2.64
regime  first-print med 3.75 SOL  gate rejects 35.7%  crash +1.7%  pool depth 67 SOL  break-even +3.12%  exit quote -1.5%

day           n        pnl    win   median
2026-12-13   79    +1.6225    66%   +12.1%
2026-12-14  221    +0.3463    52%    +3.4%

OK    no tripwire fired
```

`open 1` is a position opened after the 300th close; the stats above are the
300 the checkpoint froze.

## Pre-registered items

| item | rule | at 300 |
|---|---|---|
| `entry_notional_sol` on every row, min ≥ 0.5 | gate enforced | **300/300, min 0.500** |
| `skips["first_print_too_small"] > 0` | gate fires forward | **170** (rejects 35.7 % of first prints) |
| forced / `resume_expired` closes | zero | **0** — all 300 are `exit_reason = horizon` |
| crash rate (30 s ≤ −60 %) | ≤ 2.5 % falsification, ≤ 2.0 % v6 | **5/300 = 1.67 %** |
| PF | ≥ 1.20 promotion | **1.66** |
| PnL | > 0 promotion | **+1.9688 SOL** |
| PF / p10 / median in development range | descriptive | PF 1.66 vs 1.60 dev; p10 **−16.2 %** vs v6 −24.1 %; median **+4.3 %** vs +1.9 % dev |

**Verdict: no falsification rule fired; the deployment/promotion bar is met.**
The lane continues. `max_open` was never under pressure (peak concurrent
positions 3 of 10; one `already_open` skip).

## The executable read (item 5)

The number the canary has to match: keep the paper entry at the feed print and
mark the exit at the recorded Jupiter exit quote, instead of the feed print.

| statistic | mark (paper) | exit at Jupiter quote |
|---|---:|---:|
| total PnL | +1.9688 SOL | **+1.1062 SOL** |
| mean / trade | +0.00656 | **+0.00369** |
| median / trade | +0.00343 | **+0.00006** |
| PF / win | 1.66 / 56.0 % | **1.34 / 50.3 %** |
| mean 90 % CI | — | **[−0.00054, +0.00783]** |

The exit quote is a median **−1.54 %** below the feed exit mark (mean −1.42 %,
p10 −1.88 %). That single gap is **−0.0029 SOL/trade**, i.e. the paper mark is
about **44 % of the edge too optimistic** at the exit. The executable read is
still positive and still clears the promotion PF (1.34 ≥ 1.20), but its 90 % CI
now includes zero.

Do not confuse this with the both-quotes shadow: `quote_pnl_sol` starts from
the **entry** quote's token amount, which prices the entry better than the feed
print. Reconstructed over all 300 that round trip is +13.1 SOL — the size of the
unverified aggregator entry edge, not a fill. The canary's job is to measure it;
this document deliberately does not.

## Concentration and shape

- top 5 trades: **41.9 %** of net; top 10: **69.6 %**.
- day 1 (2026-12-13, 79 trades): **82.4 %** of net (+1.6225 SOL); day 2 (221
  trades): +0.3463 SOL. The one-day concentration is worse than at 108 trades,
  not better.
- peak **+2.1045** at close 119, trough after **+1.3145**, now **+1.9688**;
  max realised drawdown **−0.7900 SOL**.
- 5 crashes ≤ −60 %; 15 trades ≤ −25 %; best +127.6 %, worst −86.9 %.
- The 2.0 SOL line is not a rule. At 300 the sample sits just under it; it
  crossed earlier and gave it back.

## Fallback and firstquote (§4's two cohorts)

**Fallback guard.** Reconstructed from the accepted entry quote (the recorded
`entry_impact_fallback` field matches the reconstruction on all 112 rows that
carry it; 0 mismatches):

| cohort | n | PnL SOL | mean | PF | net win | median gross |
|---|---:|---:|---:|---:|---:|---:|
| fallback | 165 | +0.785 | +0.00476 | 1.43 | 42.4 % | +1.18 % |
| guarded | 135 | +1.183 | +0.00877 | 2.02 | 72.6 % | +8.30 % |

The raw split meets §4's literal condition ("if the fallback cohort is worse,
drop it"). **It is not actioned**, because the same document's 2026-12-14
correction — written before 300 — shows the split is confounded with the retry
flag, and the checkpoint confirms it:

| | n | mean SOL | PF |
|---|---:|---:|---:|
| first attempt, fallback | 85 | **+0.01456** | 2.18 |
| first attempt, guarded | 133 | +0.00863 | 1.99 |
| retry, fallback | 80 | −0.00566 | 0.41 |
| retry, guarded | 2 | +0.01804 | — |

80 of the 82 retries are fallback. Conditional on the first quote being ready
the fallback half is **better**; the raw deficit is the missing-quote cohort.
Dropping the fallback on the raw comparison would remove the wrong population
and would not be supported by this sample.

**Firstquote.** Reconstructed quote attempts for all 300 (0 mismatches against
the 106 recorded rows):

| cohort | n | PnL SOL | mean | PF | net win |
|---|---:|---:|---:|---:|---:|
| first attempt | 218 | +2.385 | +0.01094 | 2.08 | 70.6 % |
| needed a retry | 82 | −0.416 | −0.00508 | 0.46 | 17.1 % |

That full-sample retry CI is entirely below zero (**90 % CI [−0.00948,
−0.00008]**), which is the same direction as the pre-registered firstquote bar.
**It is not the decision**: the bar lives on the post-anchor window
(`entry_ts ≥ 2026-12-14T14:18Z`), which at 300 has 106 rows / **25 retries**,
so the pre-registered output is **`not yet`**:

| window side | n | mean SOL | 90 % CI |
|---|---:|---:|---|
| first attempt | 81 | +0.00674 | [−0.00088, +0.01389] |
| retry | 25 | −0.00465 | [−0.00995, +0.00063] |

At the post-anchor retry rate (25/106 ≈ 24 %) the 100-retry bar needs ~2 more
days of that flow. Nothing about the pre-anchor 57 retries may be used to
shorten it; the anchor was set on 2026-12-14 precisely so the interim look did
not consume the test.

## What this is not

- Not a live authorisation and not a size decision. Live stays
  `LIVE_TRADING_ENABLED=0`.
- Not an edge verdict. 300 closes cannot separate +0.003 from 0 at the
  per-trade sd; the 1,184-trade read is the edge read.
- Not a retune. The gate, the 30 s exit, the 0.2 SOL stake and `max_open` are
  unchanged, and the sample stays unpooled with the frozen 0.1 SOL v8, v7 and
  the canary.
- Not a fallback verdict. The clean test of the entry-route hypothesis is the
  firstquote window above, which is still open.
