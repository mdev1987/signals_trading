# v8-nocap — 300-close checkpoint

Status: **read 2026-12-18 at the 300th close.** The lane was not changed
before the read; the checkpoint uses the **first 300 closes** from
`output/paper/stream_migrate_v8_nocap_20261216`. The directory was then stopped
and frozen at 303 closes (3 post-checkpoint continuations, excluded below).
This is a deployment-behaviour checkpoint under
[`NOCAP_PREREGISTRATION.md`](NOCAP_PREREGISTRATION.md), not proof of a
persistent edge and not a live-readiness decision. Paper only;
`LIVE_TRADING_ENABLED=0`.

## Headline (first 300 closes)

```
closed 300  open 0  pending 0  pnl +1.2632 SOL  PF 1.37  win 54.0%
median +0.00218 SOL (+3.65%)  p10 -16.1%  p90 +15.4%
all 300 exit_reason = horizon  (0 forced closes)
first entry 2026-12-16 18:24:57 UTC -> 300th exit 2026-12-18 03:17:03 UTC
```

The remaining 3 closes (303 total) ended at **+1.2546 SOL, PF 1.36, 53.8 %
win** and are not part of the checkpoint.

## Pre-registered criteria

| criterion | required | result | pass |
|---|---|---|---|
| PnL | > 0 | +1.2632 SOL | yes |
| Profit factor | >= 1.20 | 1.37 | yes |
| `crash60` share | <= 2.5 % | 5 / 300 = 1.67 % | yes |
| zero forced closes | 0 | 0 | yes |
| top-5 PnL concentration | no worse than reference | **145.6 % of net** | **no** |
| first-print mix reported | report | see below | reported |

**The checkpoint fails on concentration and first-print mix.** The headline
PnL/PF/crash numbers pass, but the result is not broad-based.

## Concentration

| item | value |
|---|---:|
| best trade | +1.1697 SOL (602 % return) |
| best trade share of net PnL | **92.6 %** |
| top-5 PnL | +1.8390 SOL = **145.6 % of net** |
| top-10 PnL | +2.2779 SOL = **180.3 % of net** |
| net without best trade (299 trades) | **+0.0935 SOL, PF 1.03** |
| peak equity / max realised drawdown | +2.3632 SOL at close 235 / −1.1493 SOL |

Directentry's 300-close reference had top-5 at 41.9 % of net; the frozen
`v8-printcap10` pre-registration used 44.8 % as its reference. This sample is
several times worse. One trade carries the sample.

## First-print mix

| first qualifying print | n | PnL SOL | PF | win |
|---|---:|---:|---:|---:|
| `< 10 SOL` | 159 | **+2.2630** | **2.13** | **74.2 %** |
| `>= 10 SOL` | 141 | **−0.9998** | **0.29** | 31.2 % |
| `>= 50 SOL` | 63 | −0.5881 | 0.09 | 17.5 % |
| `>= 100 SOL` | 49 | −0.5263 | 0.01 | 8.2 % |

* **47.0 %** of entries had a first print `>= 10 SOL`; **21.0 %** `>= 50 SOL`.
* Largest recorded first print: **15,193.95 SOL** against ~67 SOL pool
  liquidity — an implausible feed value.
* 28 trades had a first print above 10× pool liquidity: **0 wins, −0.1312
  SOL**.

The no-cap premise is not supported by this sample: the large-print cohort
loses money and the positive total comes from the `< 10 SOL` cohort. This
reproduces the sign of the original directentry 602-trade decomposition.

## Hybrid quote read

Feed entry print marked at the recorded Jupiter exit quote, with only the
entry-side 1.25 % paper overlay (the exit quote already contains exit fee and
impact):

| metric | value |
|---|---:|
| hybrid PnL | **+1.0177 SOL** |
| hybrid PF / win | 1.30 / 52.7 % |
| median trade | +0.00144 SOL |
| hybrid − mark total | −0.2454 SOL (−0.00082 SOL/trade) |
| trades where hybrid < mark | 75.0 % |
| exit quote vs feed exit mark, median | −1.55 % |
| exit quote vs feed exit mark, p10 / p90 | −1.76 % / −0.40 % |
| hybrid excluding best trade | **−0.0275 SOL, PF 0.99** |

Both-quotes shadow was **+14.29 SOL, PF 5.38** — not executable; it reflects
the entry-quote token amount and is not booked PnL.

## Daily shape and statistical power

| day | n | PnL SOL | win | PF | median |
|---|---:|---:|---:|---:|---:|
| 2026-12-16 | 52 | +0.3185 | 50.0 % | 1.66 | −0.0013 |
| 2026-12-17 | 197 | +1.5774 | 57.9 % | 1.81 | +0.0042 |
| 2026-12-18 | 51 | −0.6327 | 43.1 % | 0.36 | −0.0033 |

Only **3 day-blocks**, below the ten-block operational minimum. The 90 %
block-bootstrap CI on mean mark PnL is **−0.00615 to +0.00779 SOL/trade** and
includes zero. This checkpoint is a deployment decision, not an edge verdict.

## Provenance limits

PID 151239 loaded code older than commits `9aaaf8a`–`ac35907`, so the 300 rows
lack `migration_pool_id`, `entry_pool_id` and `shadow_locked_*`. Selected-pool
matching is `unknown` on 300/300: pool-locked PnL cannot be computed and
fee-tier classification is not final. Route plans observed: 278 Pump.fun AMM,
17 DFlow, 5 OKX. Entry quote latency p50 ~105 ms; exit quote latency p50
~91 ms; exit quote lag p50 ~129 ms.

## Decision

Stop the lane and freeze `stream_migrate_v8_nocap_20261216` at 303 closes.
Do not promote, do not go live, do not retune mid-sample. The pre-registered
capped variant is re-opened in a **new** independent run directory
`stream_migrate_v8_printcap10_20261218` under
[`V8_PRINTCAP10_FORWARD_20261218.md`](V8_PRINTCAP10_FORWARD_20261218.md).
Nothing from this directory is pooled with any other sample.
