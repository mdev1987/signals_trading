# v8 pre-registration — first-print notional gate

Status: **pre-registered 2026-12-06, before the first v8 trade.**
Once the first v8 trade exists, none of the numbers or rules below may be
edited. A change is a new pre-registration and a new run directory.

This is a **new, separate paper sample**. It is never pooled with v7, v6, v5,
frozen v4, the v4 forward samples, v3/v2/v1, the archive study or the canary.

## What this tests

**One** change to v6: a mint is abandoned instead of quoted when its first
qualifying BUY print is smaller than **0.5 SOL** (`--min-first-print-sol 0.5`).
No exit, entry-timing, size, fee, venue or limit change. Exit stays the 30 s
mark that v6 uses.

It does not test a new exit. v7's 50/50 exit is dropped on the evidence in the
next section: the trades that lose the money never recover, so holding longer
cannot fix them.

## Why the loss is at entry, not at exit

v6's VPS sample was stopped by decision at 63 closed trades (see "v6 closure"
below): **−0.2841 SOL, PF 0.52, win 57.1 %**. The whole loss is three trades
(−87 %, −77 %, −61 % = −0.226 SOL). On 2,149 matched pump-amm trades from the
archive, the fate of the 30 s losers:

| 30 s return | n | 300 s median | back to ≥ 0 by 300 s |
|---|---:|---:|---:|
| ≤ −60 % | 45 | **−87.6 %** | **0.0 %** |
| −60 … −40 % | 33 | −53.7 % | 15.2 % |
| −40 … −20 % | 109 | −31.8 % | 21.1 % |
| −20 … 0 % | 539 | −0.3 % | 45.8 % |

A trade that is down more than 60 % at 30 s is down 87.6 % at 300 s and **none**
of the 45 recover. On that cohort the 50/50 exit is `−0.037 SOL` worse than the
30 s exit. The exit horizon is not the lever.

## Why the first print is the lever

Crash rate (30 s return ≤ −60 %) by the notional of the first qualifying BUY,
5,695 pump-amm trades:

| first BUY print | n | crash rate |
|---|---:|---:|
| < 0.05 SOL | 197 | **8.63 %** |
| 0.05 – 0.2 | 842 | 4.04 % |
| 0.2 – 0.5 | 959 | 2.82 % |
| 0.5 – 1 | 645 | 5.89 % |
| 1 – 5 | 697 | 4.45 % |
| ≥ 5 | 2,355 | **0.76 %** |

A dust first buy at the migration is usually a seller exiting into the pool,
not a buyer arriving. The gate is placed at 0.5 SOL: it removes the 8.6 % /
4.0 % buckets and keeps 71.3 % of the flow. The big prints arrive at a median of
1 ms, so the gate is compatible with the 150 ms deadline (99.6 % of ≥ 5 SOL
prints land inside it).

Result on the 10 development days, v6 entry (delay ≤ 150 ms) as the control:

| rule | n | PnL SOL | PF | crash | median | top-10 share of PnL |
|---|---:|---:|---:|---:|---:|---:|
| v6 (control) | 4,477 | +9.83 | 1.36 | 1.83 % | +1.9 % | 72 % |
| **v8 (first print ≥ 0.5)** | **3,193** | **+8.93** | **1.60** | **1.25 %** | +1.9 % | 78 % |

PF improves on **8 of 11 days**; PnL improves on 5 of 11. This is a **risk**
change, not a profit claim: PnL is 0.90 SOL lower, and the tail is no less
concentrated.

**The honest defect of this evidence:** the gate was selected by screening the
same 10 archive days that are used to measure it, and every local replay day has
now been used at least once. There is **no clean held-out archive day left on
this machine**. The forward lane is therefore the only out-of-sample test, and
that is what this sample is.

## Frozen rule

v6 exactly, with one change:

| item | value |
|---|---|
| signal | `action == "migrate"`, `quoteMint == WSOL` |
| gate | `quoteInPool >= 30 SOL` at the migrate event |
| venue | `pool == "pump-amm"` only |
| entry | first `buy` within **150 ms** of the trigger, notional `>= 0.01 SOL`; entry = that print (PIT) |
| **first-print gate** | **if that first qualifying print is `< 0.5 SOL`, abandon the mint and do not quote it** |
| quote | Jupiter entry quote required; impact ceiling 25 %, price gap 3× |
| exit | 30 s after entry, at the last print at/before the deadline |
| freshness | 60 s; a stale print writes off at −100 % |
| size | 0.1 SOL paper notional |
| costs | 1.25 %/side |
| cap | +999 % before amplification |
| limits | `max_open 10`, CabalSpy sampled out |
| mode | **paper only** |

The gate fires **once per mint**, on the same print that would otherwise be
accepted. A later large print does not revive an abandoned mint (tested:
`test_first_print_gate_rejects_a_dust_first_buy`). A rejected mint increments
`skips["first_print_too_small"]` and never reaches the Jupiter quote, so it also
costs no quote calls.

`entry_notional_sol` is written on every trade row so the gate can be audited
after the fact; v6 rows do not have it.

## v6 closure (recorded, no verdict)

v6 was stopped on user decision at **63 of its 300 pre-registered trades**, run
`stream_migrate_v6_deadline150_20261206b`:

```
closed 63 · open 0 · pnl −0.2841 SOL · PF 0.52 · win 57.1 %
median +4.3 % · p10 −24.1 % · best +55 % · worst −87 %
skips: liquidity_or_pool 804 · entry_window_expired 31 ·
       entry_quote_impact 52 · non_wsol_quote 44
```

This is a **protocol deviation**, stated plainly: v6 did not reach its
checkpoint, so it gets **no edge verdict** and is neither promoted nor rejected.
It stays frozen at 63 trades, is never extended, and is never pooled. Its
descriptive read is the crash decomposition above, which is what motivated v8.
The 150 ms entry fix itself behaved correctly: every fill landed in 0–105 ms.

## Why the 300-trade checkpoint cannot be a significance test

v8 per-trade PnL on the development days: mean `+0.002796 SOL`, sd `0.04811`.

| question | trades needed (t = 2) | trades needed (80 % power) |
|---|---:|---:|
| is the v8 mean > 0 | 1,184 | 2,321 |

At the v6 live rate (~126 entries/day before the gate, ~90/day after it) a
1,184-trade read is ~13 days and 2,321 is ~26 days. A 300-trade checkpoint has
a 95 % CI of roughly `[−0.0027, +0.0083]` around the development mean, i.e. it
spans zero comfortably.

So the 300-trade checkpoint is a **deployment/behavioural gate**, not an edge
verdict. This is the same convention as v5 (whose own 300-trade checkpoint was
`t = 1.86`) and v6.

## Pre-registered checkpoint (300 closed trades)

Behavioural, all of which must hold:

1. `entry_notional_sol` present on **100 %** of trades, and the minimum is
   `>= 0.5` (the gate is actually enforced, not merely configured).
2. `skips["first_print_too_small"] > 0` (the gate fires in the live stream).
3. Zero `resume_expired` / forced closes; `max_open` skips not above the v6 rate.
4. Crash rate (≤ −60 % at 30 s) **≤ 2.0 %**, against v6's 1.83 % development
   rate and 2.90 % ungated. This is a descriptive read, not a test.
5. PF, `p10` and the median inside the development range.

## Falsification rule (stop, do not extend)

If at 300 closed trades the crash rate is **> 2.5 %**, the gate did not transfer
to the forward regime. Stop the lane, write a `NOTE.md`, keep the sample
unpooled, and do not extend it. Do not retune the threshold on the same sample —
a different threshold is a new pre-registration.

If at 1,000 closed trades PF `< 1.0`, stop for the same reason.

## Promotion rule

As v5/v6: PnL > 0, PF `>= 1.20`, zero forced closes, and the gate audited at
100 %. With the explicit note that these are noise at n = 1,000 and that
promotion to live is a **cost** decision: break-even is 1.985 %/side against
1.25 % modelled. Nothing here authorises live trading.

> **Cost correction (2026-12-11):** 1.985 %/side was the *sensitivity* at which
> the development-set PnL crossed zero, not a measured fee.
> `docs/EXECUTION_COST_SPIKE.md` measures the explicit pool + platform + impact
> cost of a 0.1 SOL round trip at **0.55 %/side** (1.09 % round trip), plus
> 0.034 % fixed fees and up to 2.04 % ATA rent per position if the token
> account is not closed. The forward sample's gross edge was 0.49 %/side, so it
> breaks even at a *lower* cost than it pays. The promotion rule is unchanged;
> the cost term it refers to is now measured.

## Known risks, stated before the run

- **Selection on the development set.** The gate came out of a filter screen on
  the same days it is measured on. The forward sample is the test; the
  development numbers are not evidence of edge.
- **It may cut winners.** The gate removes 28.7 % of entries and 0.90 SOL of
  development PnL. If the forward regime's jackpots are in small first prints,
  the gate costs more than it saves.
- **Crash rate is a rare event.** 1.25 % of 300 trades is ~4 crashes; the rate
  estimate at 300 is very wide. That is why rule 4 is descriptive and rule 5
  exists.
- **Cost dominance.** Unchanged: if live all-in cost is near 1.985 %/side,
  no entry filter makes this viable.
- **Paper marks are not fills.** The lane books the last print; a live sell into
  the same book may not clear at that price.

## Never pooled

v8 is its own run directory (`stream_migrate_v8_firstprint05_<YYYYMMDD>`) and its
own line in every report. A v8 result is never used to reinterpret a frozen v5,
v6 or v7 result, and v6's 63 trades are never merged into v8.

## Terminated early (2026-12-11)

The forward lane was stopped by decision at **37 of 300 closed** on 2026-12-11
(PnL **−0.0561 SOL**, PF 0.80, win 70.3 %, entries 01:43–14:18 UTC). This is
**not** a checkpoint result: no rule above was evaluated at 300 and no verdict
is issued. The sample is stopped early and unpooled; the run directory keeps
`NOTE.md` with the reason and the final counters. No parameter was changed
before the stop, and live trading was disabled throughout.

## Reproduce the development numbers

```bash
cd /mnt/HDD/copy_work/v5
# study_oow.json (08-09, 10-03, 10-05) + study_5d.json (11-18 … 11-22)
# filter pool == "pump-amm", entry_ts - trigger_ts <= 150,
# drop baseline_px / entry_px > 1000, keep entry_notional >= 0.5
```
