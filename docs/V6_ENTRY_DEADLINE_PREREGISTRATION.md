# v6 pre-registration — 150 ms entry deadline (pump-amm)

Status: **pre-registered 2026-12-06, before the first trade.**
Once a trade exists, none of the numbers below may be edited; a change is a new
pre-registration and a new run directory.

This is a **new, separate paper sample**. It is never pooled with v5, frozen v4,
the two v4 forward samples, v3/v2/v1, the archive study or the live canary.

## Result that motivates it: v5 passed its checkpoint

v5 (`stream_migrate_v5_pumpamm_20261204`) closed its pre-registered 300-trade
sample on 2026-12-06 and passed every promote criterion:

| criterion | required | v5 actual |
|---|---|---|
| PnL | > 0 | **+0.8077 SOL** |
| PF | ≥ 1.20 | **1.373** |
| `tail40` | ≤ 12 % | **4.00 %** |
| forced closes | 0 | **0** (300/300 horizon exits) |

Win rate 59.3 %, median +6.31 %, p10 −18.93 %, p90 +29.78 %, zero
catastrophic marks. The lane was then stopped at 301 closed trades so the frozen
v5 rule is not extended further.

The edge is **not evenly distributed inside the sample**. Split by
trigger→fill delay (the same `delay_ms` the lane records):

| entry delay | trades | PnL | win rate |
|---|---:|---:|---:|
| ≤ 150 ms | 214 | **+1.0633 SOL** | 66.8 % |
| > 150 ms | 86 | **−0.2556 SOL** | 40.7 % |

A late fill is adverse selection: by the time the first qualifying buy print is
seen, the pool has already moved and the remaining edge is gone.

## Replication outside v5

`migrate_exit_study` replay, `pump-amm` only, same entry rule, 0.1 SOL,
1.25 %/side, +999 % cap. Threshold sweep on trigger→fill delay:

| window | base | ≤50 ms | ≤100 ms | ≤150 ms | ≤200 ms |
|---|---:|---:|---:|---:|---:|
| 2026-11-18…22 | +3.935 | +6.663 | +6.488 | **+6.358** | +5.893 |
| 2026-08-09, 10-03…05, 11-08/09 | +4.511 | +2.514 | +3.134 | **+3.476** | +3.844 |

- In-window, the gate is better on **5/5 days** at every threshold.
- Out-of-window it is better on **5 of 6 days**: the five days other than
  2026-08-09 go **+2.697 → +4.336** at 150 ms. The one failure is 2026-08-09
  (+1.814 → −0.86), a mania day where the four +999 % prints carried +3.739 SOL
  and arrived *late*; the gate removes exactly those jackpots. That day's median
  trigger→fill delay was 5 ms, so the regime was different in kind.
- 150 ms is picked **ex ante** as the latency budget, not as the per-window
  maximum (50 ms wins November, 200 ms wins out-of-window). All four thresholds
  show the same qualitative split, so the choice is not a fitted point.

## Frozen rule

v5, with exactly one change:

| item | value |
|---|---|
| signal | `action == "migrate"`, `quoteMint == WSOL` |
| gate | `quoteInPool >= 30 SOL` at the migrate event |
| venue | `pool == "pump-amm"` only |
| entry | **first `buy` within 150 ms of the trigger**, notional `>= 0.01 SOL`, entry = that print (PIT) |
| quote | Jupiter entry quote required; v3 guards: impact ceiling 25 %, price gap 3× |
| exit | last print at/before `entry + 30 s`, freshness 60 s, stale = −100 % write-off |
| size | 0.1 SOL paper notional |
| costs | 1.25 %/side |
| limits | `max_open 10`, CabalSpy sampled out |
| mode | paper only |

Only the entry timing changes: the first qualifying BUY print must arrive within
**150 ms of the migration trigger** (`--entry-deadline-ms 150`). The 5 s
`--entry-window-ms` stays at v5's value and governs only how long the pending
entry lives while Jupiter returns the entry quote. The two clocks are separate
on purpose: the delay that was measured and backtested is trigger→**print**, and
a Jupiter quote routinely takes 200–300 ms, so folding the quote latency into
the 150 ms deadline would expire every entry before it could open. No other
threshold, guard, exit, size, fee or venue change.

> Implementation note (2026-12-06, before the first clean trade): the first
> deploy set `--entry-window-ms 150` alone. That expired each pending entry on
> the 250 ms tick before the Jupiter quote returned, so the lane opened almost
> nothing in 40 minutes. One trade slipped through when its quote returned
> inside the window (71 ms print delay, +10.4 %); that aborted directory is
> `stream_migrate_v6_deadline150_20261206` with a `NOTE.md`, and it is **never
> pooled**. v6 was then deployed with the same run-directory name plus `b`,
> `--entry-window-ms 5000 --entry-deadline-ms 150`, before its first trade. The
> frozen rule below is what is deployed.

## Pre-registered checkpoint

- **300 closed trades** in the new run directory. Descriptive reads allowed; no
  decision before 300.
- **Promote rule:** PnL > 0, PF ≥ 1.20, `tail40` ≤ 12 %, zero forced closes.
- **Gate check:** the ≤ 150 ms cohort must itself hold PF ≥ 1.20. If the cohort
  passes but the total does not, the gate added nothing and the rule fails.
- **Fail rule:** if the rule misses, stop, write a `NOTE.md`, keep the sample
  unpooled and do not extend it.
- The 300 trades must be reached in the same run directory; no restarts into a
  fresh directory mid-sample.

## Known risks, stated before the run

- **2026-08-09 counter-example.** The gate gives up late jackpot prints. If the
  market returns to a mania regime, v6 will underperform ungated v5.
- **Edge decay.** v5's last 100 trades were roughly flat (PF 1.01) while the
  first 200 carried the sample. The gate selects better fills; it does not create
  new alpha, and it cannot help if the whole venue decays.
- **Thin flow.** 150 ms keeps ~72 % of triggers in v5 (214/300) and ~78 % in the
  Nov archive, so trade count falls by roughly a quarter.
- **Global latency shift.** If feed latency degrades above 150 ms, the lane will
  skip almost everything. Watch `entry_window_expired`; if it exceeds about half
  of triggers for a full day, pause and re-register rather than widening the
  window mid-sample.
- Entry-quote failures (110/558 in v5) now become skips instead of later fills;
  this is intended, but it removes trades the gate itself would have excluded.

## Diagnostic: last-10-hours replay (2026-12-06, not a checkpoint)

Read on the VPS from the ten completed hourly replay files
**2026-12-05 17:00 → 2026-12-06 02:00 UTC**, `migrate_exit_study`,
`pump-amm` only, 30 s horizon, 0.1 SOL, 1.25 %/side. Signal-only (the replay
has no Jupiter entry-quote guard, so it is more pessimistic than the lane):

| variant | trades | PnL | PF | win |
|---|---:|---:|---:|---:|
| base (5 s entry) | 157 | **−0.413** | 0.67 | 48.4 % |
| ≤ 50 ms | 83 | −0.108 | 0.78 | 49.4 % |
| ≤ 100 ms | 108 | −0.314 | 0.63 | 48.1 % |
| ≤ 150 ms | 124 | **−0.455** | 0.57 | 46.0 % |
| ≤ 200 ms | 137 | −0.553 | 0.54 | 44.5 % |

A 15 s horizon is less bad (base −0.258, ≤150 ms −0.171) but still negative;
10/20/30 % stops are worse (base −0.962 / −1.068 / −0.891). Horizons above
30 s are not measurable with the current harness because the print window is
capped at the baseline horizon. Per hour, the base was positive in only 3 of
the 10 hours and never by more than +0.070 SOL.

The **executed** paper set over the same window is also flat-to-negative:
v5 72 trades −0.0163 (PF 0.97) and v6 12 trades −0.0972 (PF 0.42, one −87.5 %
mark); combined 84 trades −0.1135 (PF 0.84). So the quote guard removes some
of the replay's worst trades, but not enough to make the venue positive.

**Conclusion:** the current regime has no demonstrated positive edge, and the
entry-deadline gate is not the missing piece. v6 continues only as the
pre-registered paper sample; no live promotion.

## Sample discipline

- Run directory: `output/paper/stream_migrate_v6_deadline150_20261206b`
- Deployed command: `oxfile.toml` → `--entry-deadline-ms 150`
  (`--entry-window-ms` stays `5000` for the quote)
- Never pooled with any other sample.
- Paper only: no private key is read and nothing is signed or broadcast.
