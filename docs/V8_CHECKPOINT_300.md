# v8 checkpoint at 300 — operating procedure

Status: **written 2026-12-08 with 112 of 300 closed.** This is a decision
procedure, not a new pre-registration. It adds **no thresholds** and changes no
rule in `docs/V8_FIRST_PRINT_PREREGISTRATION.md`; that document is frozen and
stays the contract. Everything below either quotes it or is explicitly labelled
an operating rule added afterwards.

> **Superseded 2026-12-11:** the forward lane was stopped early at **37 of 300**
> closes (PnL −0.0561 SOL, PF 0.80). No rule in this document was evaluated and
> **no verdict was reached**. See the run directory's `NOTE.md` and the
> 2026-12-11 entry in `docs/STREAM_MIGRATE_LANE.md`.

Because it was written after part of the sample existed, it is scored honestly:
rules marked **[pre]** come from the frozen pre-registration and are the ones
that bind; rules marked **[op]** are operational conveniences that must never
override **[pre]**.

## What 300 can and cannot decide

At 300 closed trades:

- **can** decide: keep the lane deployed or stop it (behavioural/deployment);
- **cannot** decide: whether the strategy has an edge. With a per-trade sd of
  ~9.6 %, a 300-trade mean has a 95 % CI of roughly ±1.1 %, and the paper
  sample's own development mean implies ~1,184 trades for `t = 2`.

So the outcome at 300 is binary — continue to ~1,184, or stop — and it is
answerable from the run directory alone. It is not a promotion, not a live
authorisation and not a size decision.

## The rules, in priority order

| # | rule | source | action |
|---|---|---|---|
| 1 | crash rate (30 s return ≤ −60 %) **> 2.5 %** at 300 closed | **[pre]** falsification | stop, `NOTE.md`, unpooled, do not extend |
| 2 | PF `< 1.0` at 1,000 closed | **[pre]** falsification | stop, same |
| 3 | gate audited: `entry_notional_sol` on 100 % of rows, min ≥ 0.5 | **[pre]** checkpoint 1 | if false, the gate was misconfigured: stop and audit, no verdict |
| 4 | `skips["first_print_too_small"] > 0` | **[pre]** checkpoint 2 | if false, gate never fired forward: stop and audit |
| 5 | zero `resume_expired` / forced closes | **[pre]** checkpoint 3 | any occurrence: investigate before continuing |
| 6 | PF, p10, median inside the development range | **[pre]** checkpoint 4-5 | descriptive; note it, do not retune on it |
| 7 | PnL ≤ 0 at 300 closed | **[op]** | pause, `NOTE.md`, do not extend without a new pre-registration |
| 8 | gate rejects ≥ 95 % of first prints | **[op]** | regime death signal: the absolute 0.5 cut is above the flow. Record it and decide, do not lower the cut mid-sample |

Rule 7 is deliberately *not* a stop-the-world falsification: three days of a
negative mean at n = 300 is weak evidence, but extending a negative sample for
another 900 trades is a bad use of three weeks. Rule 8 does not by itself stop
anything; it is the tripwire for the known fragility of an absolute gate.

The rejection share is
`first_print_too_small / (first_print_too_small + first_print_accepted)`. Before
2026-12-09 the monitor used closed trades as the denominator, which counted
candidates dropped later by Jupiter as gate rejections. Do not compare a new
rate against a figure computed the old way.

## What to record at 300

Run the monitor and paste its output into the lane changelog unchanged:

```bash
python3 src/v8_regime_monitor.py --run-dir output/paper/stream_migrate_v8_firstprint05_20261206
```

Then record, in `docs/STREAM_MIGRATE_LANE.md`:

1. the monitor line (closed, open, pnl, PF, win, median, t);
2. the per-day table;
3. crash count and rate, against 2.0 % development / 1.83 % v6;
4. the gate audit result and `first_print_too_small`;
5. the **executable read**: executed-style PnL with exits marked at the Jupiter
   quote instead of the feed print (this is the number the canary has to match);
6. the share of the net PnL from the top five trades, and the daily
   concentration (at 108 trades, one day was 62 % of the net — say whether that
   is still true).

Nothing in the run directory is edited. A `NOTE.md` is added beside it only if
a rule fires.

## Explicitly not allowed at 300

- **No gate retune.** The in-sample sweep (≥ 1.0 SOL gives PF 7.6 vs 4.7) is
  re-filtering the same trades that selected the gate, and it would drop 30 of
  the forward trades. A different threshold is a new pre-registration and a new
  run directory.
- **No exit change.** v7's 50/50 exit already failed all three pre-registered
  criteria, and the crash cohort never recovers.
- **No size change inside the paper sample.** Size is a canary decision with
  its own document.
- **No early stop on a win.** Stopping at 112 because +0.69 SOL looks good is
  the same protocol deviation as stopping v6 at 63.
- **No pooling** with v7, v6, v5, v4, the archive study or the canary.

## Expected timing

The live entry rate is ~2.2/hour (67 on 12-07, 25 on 12-06, ~1.8/hour on 12-08
so far), so the remaining 188 trades are roughly **3.5 days**, landing
**2026-12-11/12**. If the rate halves, it is a week. Do not change anything to
speed it up: the gate is the thing being measured.

The 1,184-trade edge read is then roughly three more weeks, and the canary in
`docs/V8_LIVE_CANARY_PREREGISTRATION.md` runs in parallel because execution
quality is a separate question.

## Daily line

`src/v8_regime_monitor.py` prints the regime line above; `--notify` sends it to
the existing Telegram chat and `--json` emits it for a script. It is read-only,
so it is safe to run against the live lane at any time. Suggested cron on the
host, just after the UTC day closes:

```bash
# crontab -e  (user crontab, no root)
10 0 * * * cd $HOME/Programming/signals_trading && \
  .venv/bin/python src/v8_regime_monitor.py --notify \
  >> $HOME/.local/share/oxmgr/logs/regime.log 2>&1
```

A non-zero exit means a **HARD** tripwire fired (crash rate or PF), so cron will
report it and the Telegram line turns red.
