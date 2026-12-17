# Pool-locked replay sensitivity — Dec 13–16 hours

Status: **replay sensitivity only, not an executable PnL result.** Run
2026-12-17 on the 12 hourly PumpAPI replay files for 2026-12-13, 14, 15 and 16
at 14:00, 15:00 and 16:00 UTC. Nothing here changes a lane, a gate, a cost
constant or the active `stream_migrate_v8_nocap_20261216` run.

## 1. Fixed pool-latency replay check

`pool_latency_check.py` (repaired, fail-closed) over the 12 files:

```
migrations 247 (missing poolId: 0) | foreign prints: 411 |
unknown-pool prints: 0 | out-of-order lines: 1 | negative-age events: 0
```

All 247 qualifying migrations had a `poolId`; 411 foreign-pool prints were
rejected in the locked read; 0 unknown-pool prints; 0 negative-age events; 1
out-of-order input line was sorted by mint event order. Entry selection gave
113 trades (68 with first print `< 10 SOL`, 45 `>= 10 SOL`; skips: 45/47 no
first print and 89/87 below the 0.5 SOL floor for any-pool / locked reads) and
**0 censored exits** in this 12-hour sample.

Locked-pool marks, paper cost 1.25 %/side and 1.55 %/side sensitivity:

| entry latency | first-print bucket | n | locked PnL @1.25% | PF | locked PnL @1.55% | PF |
|---:|---|---:|---:|---:|---:|---:|
| 0 ms | `< 10 SOL` | 68 | +0.5015 | 1.52 | +0.4171 | 1.43 |
| 0 ms | `>= 10 SOL` | 45 | +0.2349 | 1.86 | +0.1796 | 1.60 |
| 0 ms | all | 113 | **+0.7364** | 1.60 | **+0.5967** | 1.47 |
| 500 ms | all | 113 | −1.1288 | 0.32 | −1.2572 | 0.28 |
| 1,000 ms | all | 113 | −1.1749 | 0.32 | −1.3031 | 0.28 |
| 2,000 ms | all | 113 | −1.0327 | 0.34 | −1.1617 | 0.30 |

The unfiltered (`anypool`) read differs from the locked read by at most
0.0034 SOL per row, even though 411 foreign prints were rejected: on this
sample the foreign prints did not set many selected-pool entry or exit marks.
The dominant sensitivity is **entry latency**, not pool filtering: the whole
sample turns from positive at 0 ms to strongly negative at 500 ms or more.

## 2. Reserve-model comparison (`--reserve-sim`)

On the locally retained 2026-12-13 15:00 UTC file (27 qualifying migrations,
11 trades at the 0.5 SOL floor), `--reserve-sim` prices the same 0.2 SOL round
trip from the selected pool's latest constant-product reserve snapshot (pool
fee and price impact embedded; no Jupiter routing, priority fee or fill-vs-quote
slippage):

| latency | locked print PnL / PF | reserve-model PnL / PF |
|---:|---:|---:|
| 0 ms | +0.1375 / 3.20 | +0.1368 / 3.37 |
| 500 ms | −0.0310 / 0.62 | −0.0250 / 0.66 |
| 1,000 ms | −0.0199 / 0.78 | −0.0141 / 0.82 |
| 2,000 ms | +0.0281 / 1.44 | +0.0337 / 1.62 |

The two marks agree within a few thousandths of SOL on this single hour. That
is a consistency check between feed marks and the pool curve, not an execution
fill estimate.

## 3. Pool-locked stop / ratchet rerun

The stop and ratchet studies now require migration `poolId`, reject foreign and
unknown prints by default, and count them in their artifacts. Rerun on the same
2026-12-13 15:00 UTC hour with the lane's 0.2 SOL stake:

**`src/v9_stop_study.py`** (`pump-amm` gate, 0.5 SOL first print, 30 s horizon,
150 ms deadline; 11 entries, 0 censored):

| stop | n | PnL SOL | PF | stopped |
|---|---:|---:|---:|---:|
| off | 11 | +0.1375 | 3.20 | 0 |
| −15 % | 11 | +0.1492 | 3.93 | 1 |
| −25 % | 11 | +0.1255 | 2.68 | 1 |
| −35 % / −40 % / −50 % | 11 | +0.1375 | 3.20 | 0 |

**`src/v9_ratchet_study.py`** (50 bps entry and exit slippage, max hold 60 s,
baseline 30 s; 11 entries):

| trail | n | PnL SOL | PF | trails |
|---|---:|---:|---:|---:|
| off | 11 | +0.1933 | 3.27 | 0 |
| −10 % | 11 | +0.1536 | 3.90 | 3 |
| −15 % | 11 | +0.2254 | 5.26 | 1 |
| −20 % | 11 | +0.2162 | 4.47 | 1 |
| −25 % | 11 | +0.1984 | 3.48 | 1 |
| −35 % / −50 % | 11 | +0.1933 | 3.27 | 0 |

**`src/migrate_exit_study.py`** (pump-amm plus meteora, 0.01 SOL notional
threshold, 30 s horizon, 0.2 SOL stake; 27 records):

| policy | n | PnL SOL | PF |
|---|---:|---:|---:|
| baseline | 27 | +0.1046 | 1.37 |
| stop15 | 27 | +0.0283 | 1.08 |
| stop20 | 27 | +0.0802 | 1.24 |
| stop25 | 27 | +0.0575 | 1.16 |
| stop30 | 27 | +0.0767 | 1.23 |
| stop40 | 27 | +0.0614 | 1.18 |
| stop50 | 27 | +0.0482 | 1.13 |

The single-hour stop results do not support a stop change; every
`migrate_exit_study` stop level trails the baseline, and the v9 stop sample is
11 trades. The ratchet +15 %/20 % readings are one trade on one in-sample hour
and are **not** evidence to promote a ratchet: n=11, same parent stream, no
preregistered threshold, and one hour cannot estimate a forward edge. Do not
promote any stop/trail rule from these rows.

## 4. Limits and change control

* Replay sensitivity only: no Jupiter route, quote failure, priority/tip/signature
  fee, ATA rent or fill-vs-quote slippage.
* The 12 Dec hours cover 247 migrations and 113 entries; that is one short
  regime window, not a sample for promotion.
* The active `stream_migrate_v8_nocap_20261216` lane was not restarted or
  changed; live trading stayed off (`LIVE_TRADING_ENABLED=0`).

## 5. 2026-11-22 10-hour pool-locked rerun

A second, larger replay sensitivity rerun used the 10 retained hours of
2026-11-22 (14:00–23:00 UTC) with the same fail-closed pool-locked rules and
0.2 SOL stake. This is separate from the Dec 13–16 parent window and is still
replay sensitivity only.

* `v9_stop_study.py`: 56 entries, 0 censored; 15 entries skipped because the
  first qualifying print came from a foreign pool. Horizon baseline
  +0.1191 SOL (PF 1.14). Every stop reduced PnL: −15 % −0.1348 (PF 0.88,
  14 stopped), −25 % −0.1402 (PF 0.87, 9 stopped), −35 % −0.0981 (PF 0.91),
  −40 % −0.1085 (PF 0.90), −50 % +0.0982 (PF 1.11, 3 stopped).
* `v9_ratchet_study.py`: same 56 entries with 50 bps entry/exit slippage.
  Trail off +0.0157 SOL (PF 1.02); every trail was worse: −10 % −0.1737
  (PF 0.83, 29 trail exits), −15 % −0.2685 (PF 0.75), −20 % −0.4111 (PF 0.66),
  −25 % −0.0258 (PF 0.98), −35 % −0.1099 (PF 0.91), −50 % +0.0346 (PF 1.04).
* `migrate_exit_study.py`: 439 entries, 1,006 foreign prints rejected, 0
  missing pool IDs. Baseline +8.4930 SOL (PF 1.66, median +4.46 %). Stops
  changed PnL by less than ±0.16 SOL in either direction: stop15 +8.6315
  (PF 1.69), stop25 +8.5669 (PF 1.67), stop50 +8.5925 (PF 1.68), stop10
  +8.3370 (PF 1.68), stop20 +8.3946 (PF 1.66), stop30 +8.4169 (PF 1.65),
  stop40 +8.4902 (PF 1.66).

Conclusion: with pool-locked marks there is no stop or ratchet variant that
improves consistently across the two replay windows, and the Nov 22 v9 stop and
ratchet variants are all worse than their horizon baselines. Do not promote a
stop or trailing rule from these in-sample replay results.
