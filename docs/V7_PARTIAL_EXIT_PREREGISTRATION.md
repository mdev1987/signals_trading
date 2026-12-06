# v7 pre-registration — partial exit (50 % at 30 s, 50 % at 300 s)

Status: **pre-registered 2026-12-06, before the first v7 trade and before the
primary held-out replay is run.**
Once either exists, none of the numbers below may be edited; a change is a new
pre-registration and a new run directory.

This is a **new, separate paper sample**. It is never pooled with v6, v5, frozen
v4, the v4 forward samples, v3/v2/v1, the archive study or the live canary.

## What this tests, and what it does not

It tests **one** thing: whether selling half at the 30 s horizon and holding the
other half to 300 s produces a better *expected* PnL than v6's 30 s exit, without
buying back the tail that the 30 s hold exists to control.

It does **not** test a new entry, filter, stop, size, venue or cost model. It is
not a promotion of the longer horizon as an edge — it is a risk/exposure change
with a pre-registered comparison.

## Motivation

[`EXIT_HORIZON_UPSIDE.md`](EXIT_HORIZON_UPSIDE.md), 2,149 matched pump-amm
trades (join of a 30 s run and a 300 s run on `(mint, entry_ts)`, entry prices
identical):

| exit | PnL SOL | PF | med | p10 |
|---|---:|---:|---:|---:|
| 30 s (v6) | +2.52 | 1.18 | +2.0 % | −18.1 % |
| 50 / 50 | **+4.53** | **1.18** | | |
| 25 / 75 | +5.54 | 1.17 | | |
| 100 % 300 s | +6.55 | 1.16 | +3.8 % | −75.2 % |

PF is flat across the grid, so the horizon is **leverage, not alpha**. 50 / 50 is
chosen **ex ante as the midpoint**: it captures part of the convex tail without
committing fully to the −75 % p10. It is not the best point on the grid and is
not fitted to it.

The honest caveat, stated before the run: **99 % of the 30 s → 300 s delta is 10
trades of 2,151** (excluding them the delta is +0.07 SOL), and one of five
development days loses money at 300 s (11-08: +0.19 → −1.12). A 50 / 50 blend
halves that exposure but does not remove it.

Rule mismatch checked before freezing: the lane writes a leg off at −100 % if no
print arrives within 60 s of its deadline, while the study booked the last print
regardless of age. On the 2,149 matched trades the 300 s mark is 0 s old at the
median and **0.4 %** are older than 60 s, so the lane rule changes the blended
PnL by `0.00 SOL` (`+4.53` either way). The study and the lane agree.

## Frozen rule

v6 exactly, with one change:

| item | value |
|---|---|
| signal | `action == "migrate"`, `quoteMint == WSOL` |
| gate | `quoteInPool >= 30 SOL` at the migrate event |
| venue | `pool == "pump-amm"` only |
| entry | first `buy` within **150 ms** of the trigger, notional `>= 0.01 SOL`, entry = that print (PIT) |
| quote | Jupiter entry quote required; impact ceiling 25 %, price gap 3× |
| **exit** | **50 % of the notional at the last print at/before `entry + 30 s`; 50 % at the last print at/before `entry + 300 s`** |
| freshness | 60 s for **each** leg; a leg with no print in 60 s writes off at −100 % |
| size | 0.1 SOL paper notional (0.05 SOL per leg) |
| costs | 1.25 %/side, charged on each leg |
| cap | +999 % per leg before amplification |
| limits | `max_open 10`, CabalSpy sampled out |
| mode | **paper only** |

Blended return is `0.5 × r(30 s leg) + 0.5 × r(300 s leg)`, each leg capped at
+999 % and fee-adjusted independently. No other threshold, guard, entry, size,
fee, venue or limit change.

`max_open 10` is unchanged and remains adequate: entries run at ~8.4/h, so a
300 s hold gives ~0.7 concurrent positions on average. `max_open` skips must
still be reported; if they rise above the v6 rate the sample is biased and the
lane pauses.

## Implementation (paper only)

- `Position` keeps one row per signal. At the 30 s deadline it records
  `split_ts` / `split_px` and keeps holding; at 300 s it closes and books the
  blend. `trades.jsonl` gains `split_ts`, `split_px`, `split_weight` and
  `leg_returns`, and `return_pct` / `pnl_sol` become the blended values.
- Resume fallback: if a restart lands after the 30 s deadline and no print at or
  before it survives in the persisted print buffer, the split leg books at the
  final mark and the trade is counted in `split_fallback`. If that exceeds 5 %
  of the sample, the sample is void and a `NOTE.md` is written.
- **No live path.** v7 never enters live mode. A live partial sell is two
  transactions with its own fixed cost, its own quote and its own failure modes;
  it needs a separate implementation and its own canary. Nothing here authorises
  it.

## Why the checkpoint cannot be a significance test

Per-trade PnL on the 30 s study is mean `+0.00148 SOL`, sd `0.0464`. For the
50 / 50-vs-30 s difference, the paired delta is mean `+0.00094`, sd `0.0308`.

| question | trades needed (95 %) | trades needed (80 % power) |
|---|---:|---:|
| is the base edge > 0 | 3,767 | 7,688 |
| is 50 / 50 > 30 s (paired) | 4,123 | 8,414 |
| is 50 / 50 > 30 s (unpaired lane) | ~18,000 | ~37,000 |

At ~200 positions/day a 1,000-position lane is about 5–7 days and its 95 % CI
still includes zero. Calibration: **v5's own 300-trade checkpoint was
`t = 1.86`, CI `[−0.00015, +0.00554]` — not significant either.** The 300-trade
gate is a deployment/bug gate in this project, not an edge verdict.

So v7's lane checkpoint is explicitly a **behavioural gate + descriptive read**.
Any claim that v7 "beats" v6 at 1,000 positions is a claim about noise.

## Primary test (frozen): held-out paired replay

The six archive days that were **not** used in `EXIT_HORIZON_UPSIDE.md`:

`2026-08-09`, `2026-10-03`, `2026-10-05`, `2026-11-18`, `2026-11-21`,
`2026-11-22`.

Method: the 30 s marks come from the existing `study_oow.json` (08-09, 10-03,
10-05) and `study_5d.json` (11-18, 11-21, 11-22); the 300 s marks from one new
`migrate_exit_study` run on those days; join on `(mint, entry_ts)`; `pump-amm`
only; drop marks above `+1000x`; 0.1 SOL, 1.25 %/side, +999 % cap.

Pre-registered pass criteria:

1. pooled `50/50 − 30s` delta **> 0**, and
2. 50/50 `>=` 30 s on **at least 4 of the 6 days**, and
3. excluding the **top 10** delta contributions, the pooled delta is **>= 0**.

Criterion 3 is the one that matters: it asks whether the effect exists outside
the ten trades that carried the development window.

The replay is run **once**. If it fails, v7 is not deployed and the horizon
question is closed at 30 s.

## Secondary: paper lane

Only after v6 closes at its 300-trade checkpoint and that result is recorded.

- run directory `stream_migrate_v7_partial5050_<YYYYMMDD>`, 1,000 closed
  positions, same directory throughout, no restarts into a fresh directory.
- descriptive read allowed; no decision before 1,000.
- behavioural gate: 100 % of positions carry a valid 30 s mark (or counted
  fallback `<= 5 %`); zero `resume_expired`; `max_open` skips not above the v6
  rate; the blended PF, `tail40` and `p10` are inside the replay's range.
- **Fail rule:** if the blended PF `< 1.0` at 1,000, stop, write a `NOTE.md`,
  keep the sample unpooled, do not extend it.
- **Promote rule:** as v5/v6 — PnL > 0, PF `>= 1.20`, `tail40 <= 12 %`, zero
  forced closes — with the explicit note that these are noise at n = 1,000 and
  that promotion to live is a **cost** decision, not an edge decision.

## Known risks, stated before the run

- **The tail comes back.** Half the position now rides to 300 s, so the blended
  p10 moves toward −75 % and a −100 % 300 s write-off is possible on any trade.
- **Tail concentration.** The entire development gain is 10 trades. If the next
  regime's jackpots are smaller or later, the blend captures neither.
- **11-08 counter-example.** One of five development days lost money at 300 s
  (PF 0.75). Expect similar days.
- **Late thin-book prints.** The 300 s leg is exposed to stale/false prints
  (one record marked +85,024,674 %). The exit quote guard is the only defence;
  a paper mark is not a live fill.
- **Double sell cost in live.** Two transactions per round trip. On 0.05 SOL
  legs the fixed fee share doubles versus one 0.1 SOL sell. This is a paper
  sample precisely because that cost is unmeasured.
- **Cost dominance.** Break-even is 1.985 %/side against 1.25 % modelled. If the
  live all-in cost is near break-even, neither v6 nor v7 is viable.

## Never pooled

v7 is its own sample directory and its own line in every report. It is never
merged with v6, v5, the archive study or the canary, and a v7 result is never
used to reinterpret a frozen v5/v6 result.

## Reproduce (primary test)

```bash
env PYTHONPATH=src .venv/bin/python src/migrate_exit_study.py \
    --days 2026-08-09 2026-10-03 2026-10-05 2026-11-18 2026-11-21 2026-11-22 \
    --horizon-ms 300000 --horizons 60 120 180 300 --stops 10 20 30 \
    --min-liquidity-sol 30 --entry-window-ms 5000 \
    --min-notional-sol 0.01 --notional-sol 0.1 --fee 0.0125 \
    --artifact /tmp/opencode/v7_holdout.json
```

Then join against `study_oow.json` / `study_5d.json` in
`/mnt/HDD/copy_work/v5/` and apply the three pass criteria above.

## Result (2026-12-06, after the run) — **FAIL, v7 not deployed**

Run output `/tmp/opencode/v7_holdout.json`. Join: 3,531 pump-amm pairs on
`(mint, entry_ts)`, 0 `entry_px` mismatches, 0 marks above `+1000x` dropped.
0.1 SOL, 1.25 %/side, +999 % cap. Primary population is the pre-registered
**150 ms** entry (2,716 of the 3,531 pairs).

| day | n | 30 s | 50/50 | delta |
|---|---:|---:|---:|---:|
| 08-09 | 503 | −0.86 | −0.36 | +0.50 |
| 10-03 | 772 | +1.76 | +0.03 | **−1.73** |
| 10-05 | 721 | +1.01 | −0.40 | **−1.41** |
| 11-18 | 290 | +1.89 | +1.96 | +0.08 |
| 11-21 | 246 | +1.04 | +1.17 | +0.13 |
| 11-22 | 184 | −0.57 | −1.06 | −0.49 |
| **pooled** | 2,716 | **+4.28** | **+1.34** | **−2.94** |

| criterion | result |
|---|---|
| (a) pooled `50/50 − 30 s` > 0 | **FAIL** (−2.938 SOL) |
| (b) 50/50 ≥ 30 s on ≥ 4 of 6 days | **FAIL** (3 of 6) |
| (c) excluding top 10, pooled delta ≥ 0 | **FAIL** (−5.546 SOL; top 10 = +2.608) |

Sensitivity, same direction: on the full 5 s entry set (3,531 pairs) the delta is
**−3.311 SOL**, 2 of 6 days, ex-top-10 **−6.319**; on the v8-gated set (1,928
pairs) it is **−0.410 SOL**, 3 of 6 days, ex-top-10 **−2.918**. No population
passes, so the verdict does not depend on the entry-window choice.

Median per-trade delta is small and positive, so the blend is very slightly
better on the typical trade and far worse overall: the loss is entirely in the
tail, the opposite of the development story. The two days that drive the failure
(10-03, 10-05) were not in the development grid that produced `+4.53`. This is
exactly the concentration risk stated above (99 % of the development delta was 10
trades).

Consequence, as pre-registered: **v7 is not deployed, and the horizon question is
closed at 30 s.** v6/v8 keep the 30 s exit. No threshold was retried on these
days. `EXIT_HORIZON_UPSIDE.md` now carries this result as its headline.
