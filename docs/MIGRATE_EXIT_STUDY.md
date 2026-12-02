# Migrate exit-tail study: absolute stops and shorter horizons

Status: **research only. No lane, engine or sample change.** Run 2026-12-02 on
the five pre-registered archived days (`2026-11-18`/`19`/`20`/`21`/`22`) in
`/mnt/HDD/PumpAPI_Replay_Zst`, with an out-of-window check on five earlier days.
The result must not be pooled with the frozen paper samples
(`stream_migrate_v1`, `v2`, `v3`).

Question: v3's loss was five trades at or below −40 % (`−0.3510 SOL` of the
`−0.0731 SOL` total). Can an intra-horizon, point-in-time stop — or a shorter
hold — cut that left tail without giving up the 60 s post-migration pop?

Short answer: **no absolute stop helps.** Every stop reduced total PnL, because
the first print beyond the stop level gaps far through it. A **30 s hold** is the
only exit change that helped: it cuts both tail measures on 5/5 days
(`cat` 12.0 → 7.5 %, `tail40` 15.8 → 9.8 %) at roughly unchanged PnL.
**Do not deploy a stop in v4**; the only defensible exit variant is a shorter
horizon.

## Pre-registered design

Declared before the run and enforced by
[`src/migrate_exit_study.py`](../src/migrate_exit_study.py), with tests in
[`src/tests/test_migrate_exit_study.py`](../src/tests/test_migrate_exit_study.py):

| item | value |
| --- | --- |
| signal | `action == "migrate"`, `quoteMint == WSOL`, `pool in {meteora-damm-v2, pump-amm}` |
| gate | `quoteInPool >= 30 SOL` at the migrate event (frozen) |
| entry | first buy within 5 s; **lane pass**: notional `>= 0.01 SOL`; **study pass**: first buy print (the original study's timing) |
| baseline exit | last print at or before `entry + 60 s`, freshness 60 s, no fresh print = −100 % write-off |
| stop variants | exit at the first print after entry at or below `entry × (1 − stop)`; if none, the baseline mark |
| horizon variants | last print at or before `entry + h` for `h in {15, 30, 45}` s |
| costs | 1.25 %/side, 0.1 SOL notional, return capped at +999 % |
| PIT | a stop only sees prints after the entry print and at or before the deadline; no look-ahead, no backdating, no forced close beyond the horizon |
| metrics | PnL, win rate, median, PF, `cat` (return ≤ −99 %), `tail40` (return ≤ −40 %) |

## Reproduction caveat

The replay reproduces the archive's raw migration counts exactly (11-21:
**2,105 migrations, 55 non-WSOL**), so the data and the gate are right. It does
**not** reproduce the per-day trade counts in
[`STREAM_MIGRATE_LANE.md`](STREAM_MIGRATE_LANE.md):

| day | doc n | replay n (lane entry) | first hour the replay reaches doc n |
| --- | ---: | ---: | --- |
| 11-18 | 652 | 655 | 23 (full day) |
| 11-19 | 814 | 926 | 21 |
| 11-20 | 791 | 987 | 19 |
| 11-21 | 724 | 915 | 19 |
| 11-22 | 645 | 849 | 19 |

11-18 is a full-day match, but 11-19…22 match partial-day prefixes, so the
original tables were computed while those archive days were still incomplete.
The current full-day replay is the superset.

There is a second, real difference: the doc's timing check ("median 70 ms to the
first buy") matches the **first buy print** (replay: 73 ms), while the lane
requires a **0.01 SOL** print, which in the archive lands at **297 ms**. The live
v3 lane shows **80 ms**, so the live feed does not carry the archive's dust
prints. The two passes below bracket the truth: the *lane pass* is the deployed
rule on archive data; the *study pass* is the doc's timing and the closest
reproduction of the original baseline.

## Results: absolute stops

Lane entry, 4,332 trades, five days:

| policy | stop fired | win | median | PF | cat | tail40 | PnL SOL |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| baseline (60 s) | — | 54.1 % | +5.85 % | 1.23 | 12.4 % | 16.9 % | **+18.9633** |
| stop 10 % | 45.2 % | 42.4 % | +0.02 % | 1.12 | 10.8 % | 14.2 % | +9.3770 |
| stop 15 % | 38.6 % | 46.6 % | +0.57 % | 1.12 | 11.2 % | 14.9 % | +9.7933 |
| stop 20 % | 33.2 % | 49.0 % | +1.70 % | 1.13 | 11.4 % | 15.6 % | +10.8652 |
| stop 25 % | 29.5 % | 50.5 % | +3.08 % | 1.13 | 11.6 % | 16.0 % | +11.2683 |
| stop 30 % | 26.4 % | 51.4 % | +3.84 % | 1.13 | 11.8 % | 16.6 % | +11.4088 |
| stop 40 % | 21.6 % | 52.6 % | +4.79 % | 1.15 | 12.2 % | 21.6 % | +12.4370 |
| stop 50 % | 17.8 % | 53.5 % | +5.43 % | 1.19 | 12.4 % | 18.5 % | +16.0799 |

Per-day, the baseline is **5/5 positive**. Stops at 10–30 % turn 11-20
negative (`−0.5` to `−1.6 SOL`); only 40 % and 50 % stay 5/5 positive, and both
still finish below the baseline. The best stop (50 %) gives back `−2.88 SOL`
against the fixed exit.

The verdict is not an artifact of the entry rule: on 11-21 under the study's
first-buy entry the baseline is `+9.64 SOL` and the best stop is `+9.52 SOL`;
under the lane entry it is `+4.33` and the best stop `+3.91`. Both passes agree.

## Why stops fail: the fill gaps through the level

The stop cannot fill near its trigger. In these thin, fast pools the first print
at or below the level is already far below it:

| stop | fired | median fill | 25th pct fill | share filled at ≤ 2× the level |
| --- | ---: | ---: | ---: | ---: |
| 10 % | 1,957 | −12.6 % | −70.6 % | 37 % at ≤ −20 % |
| 15 % | 1,673 | −19.6 % | −100.0 % | 43 % at ≤ −30 % |
| 20 % | 1,438 | **−34.8 %** | −100.0 % | 47 % at ≤ −40 % |
| 25 % | 1,279 | −44.7 % | −100.0 % | 46 % at ≤ −50 % |
| 30 % | 1,142 | **−61.7 %** | −100.0 % | 50 % at ≤ −60 % |
| 40 % | 934 | **−100.0 %** | −100.0 % | 58 % at ≤ −80 % |

A 20 % stop fills at a median **−34.8 %**; a 30 % stop at **−61.7 %**. The stop
also converts shallow losers into realized losses: for a 30 % stop, 12.2 % of the
fired trades would have finished as winners (median +14.0 %). There is no
threshold that both avoids the gap and protects the tail, because the gap is a
property of the liquidity, not of the threshold.

## Results: shorter horizons

This is the only exit variant that helped. The original study's entry rule (first
buy print), 4,453 trades:

| policy | win | median | mean | PF | cat | tail40 | PnL SOL |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| baseline (60 s) | 56.7 % | +7.46 % | +11.91 % | 1.53 | 12.0 % | 15.8 % | +40.7296 |
| **h15** | 52.1 % | +3.46 % | +10.02 % | **1.90** | **4.6 %** | **5.7 %** | +32.5413 |
| **h30** | 56.2 % | +6.04 % | +12.32 % | **1.80** | **7.5 %** | **9.8 %** | **+42.4934** |
| h45 | 57.3 % | +7.15 % | +12.18 % | 1.64 | 10.0 % | 12.9 % | +41.9077 |

**The tail reduction is the robust part, and it is consistent.** Every one of the
five days improves on both tail measures at 30 s:

| day | cat 60 s → 30 s | tail40 60 s → 30 s | PnL delta |
| --- | ---: | ---: | ---: |
| 11-18 | 6.5 % → 3.8 % | 11.1 % → 7.1 % | −0.401 |
| 11-19 | 11.4 % → 6.3 % | 15.2 % → 8.1 % | +0.249 |
| 11-20 | 17.0 % → 12.2 % | 20.5 % → 14.9 % | −0.759 |
| 11-21 | 10.4 % → 7.1 % | 13.4 % → 8.8 % | −0.835 |
| 11-22 | 12.8 % → 6.9 % | 16.9 % → 8.9 % | +3.510 |

Combined, the 10th-percentile trade moves from **−100 %** to **≈ −30 %** on four
of five days. Two mechanics explain it:

- of the 535 trades that end at ≤ −99 % at 60 s, **62.8 % were already there at
  30 s**; the 30 s hold avoids the remaining 37 % that collapse between 30 and
  60 s.
- the 68 trades that finish above +200 % at 60 s still average **+551 %** at
  30 s (vs +627 %), so the right tail is trimmed but not destroyed.

**The PnL gain is not significant.** The paired per-trade difference is
`+0.0004 SOL` with a 95 % bootstrap interval of `[−0.0007, +0.0016]`, and four of
five days are slightly negative. The whole `+1.76 SOL` aggregate comes from
11-22 (`+3.51`). So the honest statement is: **a 30 s hold does not reliably add
PnL, but it reliably removes tail risk** — PF rises 1.53 → 1.80 and the two tail
rates fall by ~37–38 % on 5/5 days. A 15 s hold cuts the tail further but gives up
`8.2 SOL`; 45 s is a smaller version of 30 s.

**The deployed entry rule agrees.** The lane pass (4,332 trades, entry at the
first buy with notional ≥ 0.01 SOL) gives the same shape:

| policy | win | median | PF | cat | tail40 | PnL SOL | days positive |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| baseline (60 s) | 54.1 % | +5.85 % | 1.23 | 12.4 % | 16.9 % | +18.9633 | 5/5 |
| **h30** | 53.4 % | +4.25 % | **1.38** | **7.9 %** | **10.7 %** | **+21.7046** | 5/5 |
| h45 | 54.4 % | +5.48 % | 1.31 | 10.3 % | 13.9 % | +21.4140 | 5/5 |
| h15 | 48.2 % | +1.90 % | 1.31 | 4.8 % | 6.3 % | +12.1747 | 4/5 |

Both tail measures improve on **5/5 days** here too (`cat` 6.6→4.1, 11.6→6.5,
17.4→12.6, 11.1→7.5, 13.4→7.4), the 10th-percentile trade moves from `−100 %`
to `−47.9 %`, and of the 538 catastrophes 63.8 % were already there at 30 s. The
paired difference is again non-significant (`+0.00063 SOL`, 95 % interval
`[−0.00052, +0.00169]`), again concentrated on 11-22 (`+3.41` of `+2.74` total).
So **both entry passes agree on the two claims that matter: the stop fails, and
the 30 s hold cuts the tail without losing PnL.**

## Robustness: out-of-window days

The pre-registered window is five consecutive days. The archive also holds five
earlier days (`2026-08-09`, `2026-10-03`/`04`/`05`, `2026-11-08`) that were not
part of the design. They are a **different, much weaker regime** — the 60 s
baseline earns `+7.78 SOL` on 4,167 trades versus `+40.73` on the window — which
makes them a useful independent check of the two claims:

| day | n | base PnL | h30 PnL | tail40 60 → 30 s | p10 60 → 30 s |
| --- | ---: | ---: | ---: | ---: | ---: |
| 08-09 | 801 | +1.51 | +1.83 | 16.5 % → 12.1 % | −62.5 % → −48.2 % |
| 10-03 | 974 | −0.43 | **+1.43** | 8.3 % → 4.1 % | −33.7 % → −19.1 % |
| 10-04 | 989 | −0.09 | **+0.57** | 8.2 % → 3.3 % | −33.7 % → −18.7 % |
| 10-05 | 900 | +1.34 | +0.90 | 7.6 % → 3.7 % | −29.4 % → −19.0 % |
| 11-08 | 503 | +5.44 | +5.71 | 5.8 % → 3.6 % | −15.6 % → −11.6 % |

- **`tail40` improves on 5/5 days** (`9.4 % → 5.3 %` combined), `p10` improves on
  5/5, and the 30 s hold turns 10-03 and 10-04 from small losers into small
  winners.
- **the stops still fail**: `stop10 +4.12`, `stop20 +7.24`, `stop50 +7.81`
  against the `+7.78` baseline.
- the PnL gain is still not significant (`+0.00064 SOL`/trade, interval
  `[−0.00031, +0.00165]`).

Data caveat: these older archives carry the price under `"price"` rather than
`"priceSol"`; the parser now falls back and the two fields are equal on 11-08,
which has both. They also contain almost no prints at ≤ −99 % (`cat` ≈ 0), so
only `tail40` is comparable there. The `2026-11-08` directory spills into 11-09
UTC.


## Verdict

1. **No absolute stop.** Every level reduced PnL; 10–30 % broke the 5/5
   consistency; the best (50 %) still gave back `2.88 SOL`. The left tail is an
   execution-liquidity property, so a stop is the wrong instrument. This holds
   under both entry rules.
2. **The tail is not a missing filter.** v3's entry guard was the wrong
   instrument, and this study closes the exit-side version of the same question.
   The collapses do not "start" at a threshold; the pool gaps through any level
   you pick.
3. **Do not deploy a v4 stop.**
4. **The 30 s hold is the only surviving exit variant.** Under both entry rules,
   and again on five out-of-window days, it leaves PnL statistically unchanged
   (PF 1.23 → 1.38 lane, 1.53 → 1.80 study, 1.18 → 1.33 out-of-window) and cuts
   `tail40` by roughly 35–45 % on **every pass**, with the 10th percentile moving
   from −100 % to −48…−30 %. It works by truncating the late collapse, not by
   reacting to it — which is why it succeeds where the stop fails.
5. **It is in-sample.** The 30 s point was chosen after seeing a 15/30/45 grid,
   so it is a candidate, not an established edge. If it is tested forward it
   needs its own pre-registration (**v4 = the same lane, 30 s hold, same entry,
   sizing and guard**), its own sample directory, its own checkpoint, and it is
   never pooled with v2 or v3. No threshold, entry, sizing or preflight change is
   proposed here.

Reproduce:

```bash
# study pass: the original study's first-buy entry
env PYTHONPATH=src .venv/bin/python src/migrate_exit_study.py \
    --days 2026-11-18 2026-11-19 2026-11-20 2026-11-21 2026-11-22 \
    --entry-rule first --horizons 15 30 45 \
    --artifact output/backtest/migrate_exit_study/first.json

# lane pass: the deployed qualifying-buy entry
env PYTHONPATH=src .venv/bin/python src/migrate_exit_study.py \
    --days 2026-11-18 2026-11-19 2026-11-20 2026-11-21 2026-11-22 \
    --horizons 15 30 45 \
    --artifact output/backtest/migrate_exit_study/lane.json

env PYTHONPATH=src .venv/bin/python src/migrate_exit_report.py \
    --artifacts output/backtest/migrate_exit_study/first_2026-11-*.json

# out-of-window robustness (exploratory, not part of the pre-registration)
env PYTHONPATH=src .venv/bin/python src/migrate_exit_study.py \
    --days 2026-08-09 2026-10-03 2026-10-04 2026-10-05 2026-11-08 \
    --entry-rule first --horizons 30 45 \
    --artifact output/backtest/migrate_exit_study/oot.json
```

The scripts are report-only: they never sign, broadcast, gate or touch a sample.
