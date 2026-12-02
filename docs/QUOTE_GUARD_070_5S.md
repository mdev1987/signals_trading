# `scanner_pumpfun_amm_tp50_quote_guard_070_5s`: pre-registered exit-side variant

Status: **closed without a sample, 2026-12-02.** Frozen 2026-12-01 (UTC)
before any `0.70×` / 5 s trade was collected; never deployed. The strategy was
retired on the exit-path replay (see the addendum below), so this
pre-registration has no dataset. Paper only, experiment. This is a **new**
pre-registration, not a retune of `scanner_pumpfun_amm_tp50_quote_guard` (V2).
Its sample is never pooled with V2, `scanner_pumpfun_amm_tp50`,
`scanner_pumpfun_amm_quote50`, `scanner_pumpfun_amm`, or the Stage A
entry-exitability capture.

## Why this experiment

V2 (`0.50×` / 15 s) was stopped on 2026-11-30 22:21 UTC after 659 closed
trades: wallet 8.231315904 SOL, lifetime **−1.768684 SOL**, win 76.78 %, median
+21.93 %, **catastrophic 22.76 %** (gate `<16 %`), write-off 1.21 %. It failed
the catastrophic gate and was archived at
`output/paper/v2_tp50_quote_guard_final_20261130/`.

The failure is not entry selection. A read-only, post-hoc analysis of the V2
sample took each trade's **first** quote-guard probe (median 15.6 s after
entry) and compared it with the final outcome:

| group | n | first-probe ratio (median) | first `<0.01` | first `<0.50` |
| --- | ---: | ---: | ---: | ---: |
| catastrophic (`return_pct ≤ −90 %`) | 150 | **0.991** | 3 (2.1 %) | 3 (2.1 %) |
| non-catastrophic | 509 | 1.001 | 0 (0 %) | 0 (0 %) |

**~97 % of the eventual catastrophes were still at `≥0.90×` at the first
probe** (median 0.991; only 4 of 141 were below 0.90, and 3 of those were
already dust). They collapse after entry: healthy (`≥0.50×`) → dust
(`<0.01×`) took a **median 75 s** (p90 195 s; n=129 with both probes). The
first probe does not separate winners from losers (0.991 vs 1.001), so it is
not an entry signal either.

The mechanism is a slope, not a single print. V2 waits for the full-size quote
to fall **below 0.50×** before selling. By then the pool is often at dust. A
higher trigger and a faster probe should sell mid-slope, recovering more of the
position, at the cost of some premature exits.

This analysis is **hypothesis-generating**, not a pre-registered result. The
`0.70×` / 5 s variant is the pre-registered test of that hypothesis on a new
sample.

### Addendum 2026-12-02: the 15 s paths look like a cliff, not a slope

The rationale above says the collapse is "a slope, not a single print". The
V2 probe paths do not support that at 15 s resolution. Of the 150 catastrophic
trades, **94 %** lose more than `0.50` of executable value in the **single
15 s interval** before the guard exit (median step `1.078`: median `1.093` on
the probe before the collapse, `~0.001` on the collapse probe). The "median
75 s healthy → dust" figure is the time between the last healthy probe and the
dust probe; it is not evidence of intermediate values, and there are almost
none.

Consequence: a reactive stop at any cadence slower than the fall observes the
collapse only after it has happened. The `0.70×` / 5 s variant can help only
if the fall takes longer than 5 s. The 15 s data cannot resolve that, and the
prior is now weaker than this document originally stated. The rule below is
unchanged and still frozen; this addendum changes the expected value, not the
pre-registration.

## Pre-registered rule

| item | value |
| --- | --- |
| lane / rule name | `scanner_pumpfun_amm_tp50_quote_guard_070_5s` |
| channel / entry | identical to V2: first card per mint, `dex == Pumpfunamm`, `20,000 <= liquidity_usd < 100,000`, first BUY print at/after card + 5 s, retry to +60 s |
| size / wallet / concurrency | 0.1 SOL, 10 SOL paper wallet, at most 10 open positions |
| take profit | unchanged: mark reaches `+50 %` **and** a full-size sell quote returns `>= 1.00×` the entry cash cost |
| quote guard | every **5 s**, a **full-size** sell quote; sell when the net ratio is **strictly below 0.70** |
| first probe | `entry + 5 s` (one interval after entry; V2 was `entry + 15 s`) |
| guard measure | `size × quote_price × (1 − slippage) × (1 − fee)` over `entry_value + entry_fee` (the existing `preflight_exit_value_ratio`) |
| full-size route unavailable | unchanged V2 policy: record `unavailable`; only a **terminal** route/size failure probes the `0.5 / 0.25 / 0.1 / 0.01` fractions once in that check; timeouts/5xx retry at the next interval |
| fallback | unchanged hard sale at `entry + 5 min` |
| preflight guard | unchanged `0.90×` |
| fees / slippage | unchanged `1.25 %` per side model, 50 bps start, 1000 bps cap |
| recovery | `output/recovery/scanner_pumpfun_amm_tp50_quote_guard_070_5s_trade.sqlite3` (separate file) |
| mode | paper only; live is refused |

The parameters are frozen in `src/paper_bot/signals.py` (new
`SCANNER_TP50_QUOTE_GUARD_070_5S_*` constants). `LiveConfig` fills them in from
the rule name and refuses a different value, exactly as V2 does, so a typo
cannot silently start a different experiment under the same lane name.

### Coupled parameter (declared, not hidden)

The engine reuses `quote_guard_interval_ms` for the TP-confirmation cadence
(`_tp_confirmation_due`). With a 5 s guard interval, TP confirmation also runs
at 5 s. This is part of the frozen variant, not a separate retune. The report
splits guard-fired and TP-confirmed exits so the effect is visible. Decoupling
the two intervals is a **different** pre-registration.

### Request load

At most 10 concurrent positions, one in-flight guard probe per position, and a
5 s cadence: at most ~2 guard quote requests/s, plus TP confirmation. The
existing in-flight flags prevent bursts inside a check. The report records
`quote_rate_limited` and `unavailable` counts; material rate limiting is a
finding, not a reason to change the interval mid-sample.

## Relation to Stage A / Stage B

Stage A (`scanner_pumpfun_amm_entry_exitability_v1`, shadow mode) measures
whether a position is **sellable at the entry decision**. This variant is
**exit-side**: it changes when an open position is sold. They are
complementary, not alternatives.

The V2 first-probe evidence predicts Stage A will show ~98 % PASS and Stage B
(the entry gate) would reject at most ~2 % of catastrophes. If the Stage A
report confirms that, Stage B is closed and this variant is the next honest
test. If Stage A instead finds a large entry-time dust share, Stage B becomes
the priority and this variant waits.

## What is recorded

Same trade fields as V2 (`quote_guard_ratio`, `quote_guard_checks`,
`quote_guard_unavailable`, `quote_guard_min_ratio`, `quote_guard_evidence`,
`quote_guard_partial_probes`, `tp_confirmation_*`, `exit_quote_*`). The guard
threshold and interval are in the recovery fingerprint, so a typo cannot start
a different experiment under the same name. `near_zero_exit` classification
and the PIT `exit_reason` preservation are unchanged.

## Acceptance gate

The existing scanner gate (`docs/SCANNER_EVIDENCE.md`), unchanged:

- at least 300 closed trades over at least five UTC days;
- positive realized PnL;
- median `return_pct >= +10 %`;
- catastrophic exits (`return_pct <= −90 %`) strictly below 16 %;
- write-offs (`no_route`) strictly below 16 %;
- `run_integrity == VALID`.

The experiment-specific question is whether the catastrophic rate falls below
16 % **without** giving up the median. A variant that lowers the catastrophic
rate but turns the median negative does not pass. A variant that raises the win
rate with the same tail does not pass.

## Evaluation

Compare with the **archived V2 sample** (`0.50×` / 15 s, 659 trades) and the
frozen lane, never pooled. Report at least:

- net realized PnL, win rate, median, catastrophic and write-off shares;
- guard fire rate and the realized PnL of guard-fired positions;
- **premature-exit opportunity cost**: guard-fired positions that would have
  recovered above `0.70×` (and above `1.00×`) by the five-minute mark,
  measured from the last in-horizon mark or a streamed counterfactual where
  the mark is stale;
- the ratio at which the guard fired (distribution) and the time from entry;
- `unavailable` / `quote_rate_limited` probes per position;
- TP-confirmed vs TP-unconfirmed marks and their realized outcomes;
- day-split and mint-split, with concentration reported.

## Ordering / blocks

1. **Stage A must be reviewed first.** The entry-exitability capture is running
   in `output/paper/live_20261130_222303`; only one lane may use the Telegram
   session. Do not start this variant until Stage A is complete and reviewed.
2. **Implement the new rule** (constants, `SUPPORTED_RULES`, `SCANNER_RULES`,
   `PAPER_ONLY_RULES`, `RULE_DESCRIPTIONS`, `LiveConfig` validation,
   `run_bot.sh`, tests) as a separate commit. This document is the
   pre-registration; it is not the implementation.
3. **First start without `--resume`** to seed the recovery snapshot, then
   restore `--resume`.
4. **Do not resume V2's snapshot** under this rule. The samples are separate.

## Deploy / switch back (after implementation)

```bash
# first start of the variant
env PYTHONPATH=src RULE=scanner_pumpfun_amm_tp50_quote_guard_070_5s RESUME=0 ./run_bot.sh paper

# later restarts (paper only)
env PYTHONPATH=src RULE=scanner_pumpfun_amm_tp50_quote_guard_070_5s RESUME=1 ./run_bot.sh paper
```

Switching `RULE` back resumes that lane's own snapshot. The samples are never
merged.

## What this experiment does not do

- It does not change entry selection, the liquidity band, the five-minute
  horizon, sizing, concurrency, the preflight `0.90×`, or the fee model.
- It does not retune V2, the frozen lane, or Stage A.
- It does not claim a quote is a fill; a failed route is evidence, never a sale.
- It does not pool samples or revise V2's verdict.
- It does not ship anything; a pass is a candidate for a separate, fresh
  pre-registration.

## What would close it

- Catastrophic rate stays at or above 16 %.
- Median return falls below +10 %, or realized PnL is not positive.
- Premature exits erase the tail gain (guard-fired positions that recover
  above `0.70×` by the deadline dominate).
- Material `quote_rate_limited` or `unavailable` load makes the 5 s cadence
  unusable.

## Change control

Any change to lane, entry, size, guard ratio, guard interval, TP, fallback,
cohort, split, metric, fee, or acceptance after freezing is a **new**
pre-registration on a **new** sample — not a revision of this one. Nothing here
is deployed.
