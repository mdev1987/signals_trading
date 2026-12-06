# Longer horizons (60–300 s): does holding past the 30 s exit add PnL?

> **Result: the upside did not replicate. Closed at 30 s.**
> The primary held-out test (6 days, 2,716 matched pump-amm pairs at the
> pre-registered 150 ms entry — see
> [`V7_PARTIAL_EXIT_PREREGISTRATION.md`](V7_PARTIAL_EXIT_PREREGISTRATION.md))
> found **50/50 = +1.34 SOL vs 30 s = +4.28 SOL, delta −2.94 SOL**: criterion (a)
> failed, 50/50 beat 30 s on only **3 of 6 days** (b failed), and excluding the
> top 10 contributions the delta is **−5.55 SOL** (c failed). The full 5 s entry
> set gives −3.31 SOL / 2 of 6 / −6.32 SOL, and the v8-gated set −0.41 / 3 of 6 /
> −2.92, so no population passes. The gain shown in the development grid below
> was carried by a handful of trades and does not survive out of sample. **The
> 30 s exit stands.** Read the sections below as the development study that
> motivated the test, not as an estimate of edge.

Status: **research only. No lane, engine, sample or pre-registration change.**
Run 2026-12-06 on `/mnt/HDD/PumpAPI_Replay_Zst`. Signal-only: the replay has no
Jupiter entry-quote guard, so it is more pessimistic than the paper lane.

This extends [`MIGRATE_EXIT_STUDY.md`](MIGRATE_EXIT_STUDY.md), which tested
`15/30/45/60 s` and chose the 30 s hold for **tail control at unchanged PnL**.
It did not ask what happens *past* 60 s. v5/v6 exit at 30 s, so the question is
whether the 30 s exit is leaving the right tail on the table.

## Design

| item | value |
| --- | --- |
| signal | `migrate`, `WSOL`, `pump-amm` only, `quoteInPool >= 30 SOL` (frozen v5 gate) |
| entry | first buy print `>= 0.01 SOL` within 5 s (the deployed lane rule) |
| horizon grid | 60 / 120 / 180 / 300 s, plus the 30 s baseline from the 30 s run |
| comparison | per-trade join on `(mint, entry_ts)` between a 30 s run and a 300 s run |
| days | `2026-11-19`, `2026-11-20`, `2026-10-04`, `2026-11-08` |
| costs | 1.25 %/side, 0.1 SOL notional, return capped at +999 % |
| artifact screen | drop records with a mark above `+1000x`; 2 of 2,151 |

The join is sound: `entry_px` matched exactly on all 686 + 1,465 pairs
(0 mismatches), and the migrate rejects are identical between the runs.

## Result: PnL rises with the horizon, and so does the left tail

2,149 matched pump-amm trades, artifacts removed:

| exit | PnL SOL | PF | win | median | p10 |
| --- | ---: | ---: | ---: | ---: | ---: |
| **30 s (current)** | **+2.52** | 1.18 | 41.0 % | +2.0 % | **−18.1 %** |
| 60 s | +1.89 | 1.10 | 53.2 % | | |
| 120 s | +0.56 | 1.02 | 52.3 % | | |
| 180 s | +4.71 | 1.15 | 52.4 % | | |
| 300 s | **+6.55** | 1.16 | 52.8 % | +3.8 % | **−75.2 %** |

The curve is **not monotone** (60 s and 120 s are worse than 30 s), which is the
first sign that the gain is not a smooth effect. PF is roughly flat
(1.16–1.20) across the whole grid: holding longer does not improve the
gain/loss ratio, it increases exposure to the same distribution — and it
restores exactly the −75 % tenth percentile that the 30 s hold was chosen to
remove (`MIGRATE_EXIT_STUDY.md`: p10 −100 % → −30…−48 % at 30 s).

## The gain is ~10 trades

Delta of the 300 s exit over the 30 s exit, 2,151 trades:

- total `+5.04 SOL`; 1,324 trades improve, 826 get worse
- **top 5 trades = 62 % of the delta; top 10 = 99 %**
- **excluding the top 10, the delta is `+0.07 SOL`**

Per day, the 300 s hold wins 4 of 5 and loses badly on one:

| day | n | 30 s PnL / PF | 300 s PnL / PF |
| --- | ---: | ---: | ---: |
| 10-04 | 970 | +0.45 / 1.08 | +2.49 / 1.12 |
| 11-08 | 277 | +0.19 / 1.15 | **−1.12 / 0.75** |
| 11-09 | 217 | +0.12 / 1.07 | +0.63 / 1.20 |
| 11-19 | 371 | +1.81 / 1.65 | +3.96 / 1.62 |
| 11-20 | 314 | −0.05 / 0.98 | +0.58 / 1.09 |

## Partial exits are a clean risk dial

Sell a fraction at 30 s, the rest at 300 s, same 2,149 trades:

| 30 s / 300 s | PnL SOL | PF |
| --- | ---: | ---: |
| 0 / 100 % | +6.55 | 1.16 |
| 25 / 75 % | +5.54 | 1.17 |
| **50 / 50 %** | **+4.53** | **1.18** |
| 75 / 25 % | +3.52 | 1.20 |
| 100 / 0 % (current) | +2.52 | 1.18 |

PF barely moves. So the horizon choice is **leverage, not alpha**: the 30 s exit
is not buying a better risk-adjusted return, it is just taking less of the same
bet. A partial exit lets you pick the point without degrading PF.

## Data artifact warning

One 300 s record is physically impossible: `3LkaDDxvtosa` enters at
`4.116e-07` and marks `3.499e-01` at 300 s — a **+85,024,674 %** move. The PnL
model caps it at +999 %, so it books `+1.00 SOL` as a win. A live sell would
never fill there. Any longer-horizon rule exposes the strategy to more of these
late thin-book prints, which is precisely what the lane's quote guard exists to
reject. Screen replay tails before trusting them.

## Why the entry side is not the answer either

Same day set, 5,699 pump-amm trades at the 30 s exit (the 10-day baseline of
`study_oow.json` + `study_5d.json`):

- **the edge is 10 trades.** Total `+8.45 SOL`; the top 1 % of trades carry
  206 %, the **top 10 carry 95 %**, the top 20 carry 134 %, and everything
  outside the top 20 is `−2.89 SOL`. Median trade `−0.0006 SOL`.
- it is nonetheless significant: mean `+0.00148 SOL`, `t = 2.41`, bootstrap
  95 % CI `[+0.00033, +0.00276]`, `P(mean <= 0) = 0.006`.
- **runners are not predictable from anything available at entry.** The rate of
  `>= +100 %` is 1.4 % overall and flat across `liquidity_sol` (1.4 % at the
  60–100 SOL bucket that holds 5,631 of 5,699), `mcap_sol` (1.5 % / 1.3 %),
  `initial_buy`, entry-print notional (1.0–2.3 %), prints in the first 30 s and
  token program.
- **the one filter that raises the win rate destroys the PnL.** Capping the
  entry print at `<= 1.2x` the trigger print lifts win rate 40.9 % → 49.8 % but
  cuts PnL `+8.45` → `+3.05`, because the capped trades are the runners. Raise
  the filter and you only remove tickets from the same lottery.
- a minimum entry-print notional of 0.5 SOL is the best of the bunch and is
  still not a fix: PF 1.19 → 1.39, PnL `+8.45` → `+8.94`, win 40.9 % → 37.0 %.
- **cost is the whole margin.** Break-even is **1.985 %/side**; the study models
  1.25 %. At 0 % the same trades make `+23.09 SOL`, at 1.5 % `+5.56`. The
  measured paper-print-vs-Jupiter-quote gap on the v5 entries is **+1.18 %
  median**, on top of the pool fee. If live all-in cost exceeds ~2 %/side this
  loses no matter how it is tuned.

## Verdict

1. **Holding longer is not a profitability lever.** It raises total PnL
   ~2.6× on paper, but ~99 % of the gain is 10 trades, the curve is
   non-monotone, one of five days loses money, and the left tail returns to
   −75 %.
2. **It is a risk-appetite dial.** PF is flat from 30 s to 300 s; a 50/50
   partial exit gives +4.53 at PF 1.18. If more PnL is wanted, this is the
   honest way to take it — with the drawdown that comes with it.
3. **Do not deploy it as "the fix."** It contradicts the reason 30 s was chosen
   and it is in-sample. If it is ever tested forward it needs its own
   pre-registration (same entry, partial exit, own sample dir, own checkpoint)
   and must never be pooled with v5/v6.
4. **Entry filters are not the answer either.** The winners are 1.4 % of trades
   and no pre-entry feature predicts them; the only filter that raises the win
   rate lowers PnL. v5/v6 are not under-filtered.
5. **Cost is the one lever with real headroom.** Break-even is 1.985 %/side
   against 1.25 % modeled and a measured +1.18 % median print-to-quote gap.
   Whatever is promoted must measure the live all-in cost first; sizing and
   fixed-fee amortisation are the only structural ways to widen that margin.

## Reproduce

```bash
env PYTHONPATH=src .venv/bin/python src/migrate_exit_study.py \
    --days 2026-11-19 2026-11-20 --horizon-ms 300000 \
    --horizons 60 120 180 300 --stops 10 20 30 \
    --min-liquidity-sol 30 --entry-window-ms 5000 \
    --min-notional-sol 0.01 --notional-sol 0.1 --fee 0.0125 \
    --artifact /tmp/opencode/hlong.json

env PYTHONPATH=src .venv/bin/python src/migrate_exit_study.py \
    --days 2026-10-04 2026-11-08 --horizon-ms 300000 \
    --horizons 60 120 180 300 --stops 10 20 30 \
    --min-liquidity-sol 30 --entry-window-ms 5000 \
    --min-notional-sol 0.01 --notional-sol 0.1 --fee 0.0125 \
    --artifact /tmp/opencode/hweak.json
```

Artifacts kept at `/mnt/HDD/copy_work/v5/hlong.json` and `hweak.json`; the 30 s
side is `study_5d.json` / `study_oow.json` in the same directory.
