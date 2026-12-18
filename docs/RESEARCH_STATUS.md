# Research status — 2026-12-18

**Current (2026-12-18):** the deployed lane is **v8-printcap10** (forward
re-test) in a new run directory
`output/paper/stream_migrate_v8_printcap10_20261218`, paper-only
(`LIVE_TRADING_ENABLED=0`). It re-runs the single rule "abandon a mint whose
first qualifying BUY print is `>= 10 SOL`" in a fresh sample; see
[`V8_PRINTCAP10_FORWARD_20261218.md`](V8_PRINTCAP10_FORWARD_20261218.md). The
previous **v8-nocap** sample
(`output/paper/stream_migrate_v8_nocap_20261216`) was stopped and frozen at
**303 closed** after its **300-close checkpoint failed on concentration and
first-print mix**: +1.2632 SOL, PF 1.37, win 54.0 %, `crash60` 1.67 %, 0 forced
closes, but top-5 PnL was **145.6 % of net**, the best trade alone was
**92.6 %**, and excluding it left +0.0935 SOL at PF 1.03. The `>= 10 SOL`
first-print cohort lost −0.9998 SOL (PF 0.29) while `< 10 SOL` made +2.2630 SOL
(PF 2.13); hybrid quote PnL was +1.0177 SOL (PF 1.30) and −0.0275 SOL without
the best trade. Full record:
[`V8_NOCAP_CHECKPOINT_300.md`](V8_NOCAP_CHECKPOINT_300.md). The earlier
`v8-printcap10_20261216` sample stays frozen at **15 closed, +0.0071 SOL, PF
1.0312** and is never extended or pooled. The parent **v8-directentry** sample
(`stream_migrate_v8_directentry_20261213`) is frozen at its last trade; its
**300-close checkpoint on 2026-12-14 23:31 UTC** was **+1.9688 SOL, PF 1.66,
56.0 % win, median +4.3 %, crash 1.67 %, 0 forced closes** (hybrid read
+1.1062 SOL, PF 1.34). Relevant pre-registrations:
[`DIRECTENTRY_PREREGISTRATION.md`](DIRECTENTRY_PREREGISTRATION.md),
[`FIRSTQUOTE_PREREGISTRATION.md`](FIRSTQUOTE_PREREGISTRATION.md),
[`PRINTCAP_PREREGISTRATION.md`](PRINTCAP_PREREGISTRATION.md),
[`NOCAP_PREREGISTRATION.md`](NOCAP_PREREGISTRATION.md) and
[`V8_PRINTCAP10_FORWARD_20261218.md`](V8_PRINTCAP10_FORWARD_20261218.md); the
directentry checkpoint is
[`V8_DIRECTENTRY_CHECKPOINT_300.md`](V8_DIRECTENTRY_CHECKPOINT_300.md). Live
trading is disabled. The firstquote gate was **shelved** on 2026-12-16 (retry
cohort mean −0.00415 SOL/trade, 90 % CI included 0). The archive replay that
had argued against the cap has implausible print artifacts and is superseded
as evidence by the two live samples, which both show the `>= 10 SOL` cohort
losing. The narrative below is the research trail from 2026-12-06 and is kept
as evidence.

Historical status (2026-12-06): **v4 and v5 passed their pre-registered paper checkpoints and are
frozen. v5 (`pump-amm` only) closed 300 trades at +0.8077 SOL, PF 1.373,
`tail40` 4.0 %, zero forced closes. A v6 variant that only cuts the entry
window to 150 ms is pre-registered and now running; no strategy is authorised
for live trading.** This page is the entry point for anyone reopening the
project; it records what was tested, what failed, and what would have to be true
to start again.

## What is deployed

The **stream migrate lane** (`src/stream_migrate_lane.py`, rule
`scanner_pumpfun_amm_migrate_liquidity_v1`) trades WSOL-quoted pump.fun
migrations with `quoteInPool >= 30 SOL`, records RugCheck/Helius on every
migration (CabalSpy sampled out pending a credit budget), and quotes every buy
and sell through Jupiter. The last sample,
`output/paper/stream_migrate_v4_hold30`, is the pre-registered 30 s-hold
variant. It reached its **300-trade checkpoint on 2026-12-03**: **+2.0565 SOL,
PF 1.92, `tail40` 5.0 %**, which passes the pre-registered promote rule
(`tail40` ≤ 12 %, PnL > 0, PF ≥ 1.20). That sample is **frozen and stopped**.
A fresh forward paper validation with the identical v4 config ran
2026-12-03 23:36 → 2026-12-04 06:56 UTC in
`output/paper/stream_migrate_v4_hold30_forward_20261204` and **failed**:
**86 closed, −0.5040 SOL, PF 0.561**, win rate 53.5 %, `tail40` 9.3 %,
p10 −38.7 %. The loss was concentrated in 13 `meteora-damm-v2` trades
(−0.3392 SOL) and a 05:00 UTC collapse cluster; `pump-amm` was roughly flat.
It is stopped, has a `NOTE.md`, and is **never pooled** with the frozen 300.
A second forward paper run with the identical v4 config started 2026-12-04
07:08 UTC in `output/paper/stream_migrate_v4_hold30_forward_20261204b` and was
**stopped** after **8 closed, −0.2225 SOL** (2 wins); its Meteora clone cohort
lost **−0.2189 SOL over 5 trades**, one −100 %, while its 3 `pump-amm` trades
were **−0.0036 SOL**. A five-hour archive replay
(03:00–08:00 UTC) reproduced every trade common to the two paper runs exactly;
its signal-only **+0.6649 SOL** is one **+0.9719 SOL stale-print artifact**
(`14Vt4eAF`, quote/feed 65×, correctly rejected by the gap guard), and the
signal is **−0.3069 SOL** without it. The executable paper set in that window
lost **−0.5564 SOL over 44 trades**. The [`v5 pump-amm-only variant`](V5_PUMPAMM_PREREGISTRATION.md)
kept every v4 rule and dropped the Meteora venue. It started **2026-12-04
08:29 UTC** in `output/paper/stream_migrate_v5_pumpamm_20261204` (oxmgr app 46)
and reached its **300-trade checkpoint on 2026-12-06**: **+0.8077 SOL, PF 1.373,
`tail40` 4.00 %**, win rate 59.3 %, zero forced closes — it **passes** the
promote rule and is **frozen at 301 closed trades**. Inside that sample, fills
within 150 ms of the trigger made **+1.0633 SOL (214 trades, 66.8 % wins)** while
slower fills lost **−0.2556 SOL (86 trades, 40.7 %)**. The
[`v6 entry-deadline variant`](V6_ENTRY_DEADLINE_PREREGISTRATION.md) therefore
keeps every v5 rule and only sets `--entry-deadline-ms 150` (the 5 s quote
window is unchanged); it started **2026-12-06** in
`output/paper/stream_migrate_v6_deadline150_20261206b` and is
never pooled with v5. (The first v6 directory, `..._20261206`, was aborted
after one trade when the 150 ms window also capped the quote; it has a
`NOTE.md` and is never pooled.) v6 was **stopped by decision at 63 of 300
trades** (−0.2841 SOL, PF 0.52, win 57.1 %; three trades = −0.226 SOL of the
loss) and is frozen there with no edge verdict — the 150 ms gate itself worked,
every fill landed in 0–105 ms. All forward v4 samples are diagnostic and
never pooled.

The exit question is closed at 30 s, and the held-out test is why: the
pre-registered 6-day comparison in
[`V7_PARTIAL_EXIT_PREREGISTRATION.md`](V7_PARTIAL_EXIT_PREREGISTRATION.md)
(2,716 matched pump-amm pairs at the 150 ms entry) found **50/50 = +1.34 SOL vs
30 s = +4.28 SOL, delta −2.94 SOL**, with 50/50 better on only 3 of 6 days and
−5.55 SOL excluding the top 10 contributions — **all three criteria fail**, so v7
was not deployed. The full 5 s set (−3.31 / 2 of 6 / −6.32) and the v8-gated set
(−0.41 / 3 of 6 / −2.92) fail too. This reverses the development grid
(+4.53 vs +2.52) in [`EXIT_HORIZON_UPSIDE.md`](EXIT_HORIZON_UPSIDE.md), whose
+999 % tail was 10 trades. Independently, on 2,149 matched trades **0 of the 45
trades down ≥60 % at 30 s recover to ≥0 by 300 s** (median −87.6 %), so 50/50
cannot fix the cohort that causes the loss either.
The [`v8 first-print gate`](V8_FIRST_PRINT_PREREGISTRATION.md) attacks entry
instead: a mint whose first qualifying BUY print is < 0.5 SOL is abandoned, which
on the 10 development days cut the ≤−60 % crash rate from 1.83 % to 1.25 % and
raised PF from 1.36 to 1.60 at 0.90 SOL lower PnL. It started **2026-12-06** as
oxmgr app 51 in `output/paper/stream_migrate_v8_firstprint05_20261206`; it was
selected on the same days it is measured on, so only the forward sample tests it.
Its 300-trade checkpoint is behavioural; ~1,184 trades are needed for a t = 2
read. First live hours: 9 closed, +0.0842 SOL, 9/9 wins, gate audited (all rows
carry `entry_notional_sol`, min 0.50), 20 of 29 first prints rejected as dust.
The first-print distribution has been shrinking for weeks (median ~80 SOL in
early October, 0.50 SOL on 11-20…11-22), so the absolute 0.5 cut now sits at the
median; in the recent regime ≥0.5 gives PF 2.18 / crash 1.38 % against PF 0.73 /
3.45 % below it, but the threshold is regime-dependent by construction. See
[`V8_FIRST_PRINT_ADDENDUM.md`](V8_FIRST_PRINT_ADDENDUM.md).
The v3 sample
(50 trades, −0.0731 SOL, `NOTE.md`), v2 (33, +0.1491 SOL) and the pre-quote v1
prefix (7, −0.0814 SOL) are frozen and never pooled. The old channel lane is
stopped (`oxmgr app 36`, status `stopped`), and no strategy is authorised for
`--mode live`. The live-readiness review is
[`LIVE_READINESS_REVIEW.md`](LIVE_READINESS_REVIEW.md). The prepare/guard/
execute adapter it specified is now **implemented paper-first and tested**
(2026-12-04), and a paper smoke of the adapter passed on the VPS. Live remains
off by default and needs `--mode live --execute` plus
`LIVE_TRADING_ENABLED=1`. The 0.02 SOL canary is **pre-registered but not
active** in [`CANARY_PREREGISTRATION.md`](CANARY_PREREGISTRATION.md): the host
has no funded canary wallet, no `SOLANA_PRIVATE_KEY` and no
`LIVE_TRADING_ENABLED=1`, so no live trade has been signed or broadcast.

## Retired on evidence

| strategy | verdict | why |
| --- | --- | --- |
| `scanner_pumpfun_amm` (frozen 5-min, TP50, quote-guard, V2) | **retired** | Stage A early-stopped at 322/500 with −1.154 SOL; V2 exit replay has no gross edge; the catastrophic tail is a 15 s cliff |
| `scanner_pumpfun_amm_entry_exitability_v1` (Stage A shadow) | **closed** | 0/322 dust, 100 % PASS — the entry was never the exitability problem |
| `quote_guard_0.70x_5s` | **closed without a sample** | never deployed; superseded by the cliff result |

Evidence: `SCANNER_EVIDENCE.md`, `ENTRY_EXITABILITY_IMPL.md`,
`ENTRY_EXITABILITY_STAGE_A.md`, `QUOTE_GUARD_070_5S.md`, `EXIT_POLICY_STUDY.md`.
Final archive: `output/paper/stage_a_entry_exitability_final_20261202/` on the
VPS (13 MB: reports, trades/entries/skips/signals, recovery DB, Debot data).

## Positive result — stream migrate lane (`STREAM_MIGRATE_LANE.md`)

New signal source: the PumpAPI websocket, not the Telegram channel. Trigger is
a **migration** out of the pump.fun bonding curve, gated on
`quoteInPool >= 30 SOL`, held **60 s**, fees 1.25 %/side, 0.1 SOL.

| day | n | median | win | cat | PF | PnL SOL |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 11-18 | 652 | +3.3 % | 58.4 % | 7.4 % | 1.94 | +8.70 |
| 11-19 | 814 | +6.4 % | 64.9 % | 10.4 % | 1.97 | +11.10 |
| 11-20 | 791 | +4.0 % | 58.3 % | 18.8 % | 1.18 | +1.59 |
| 11-21 | 724 | +7.7 % | 64.2 % | 12.3 % | 1.76 | +7.40 |
| 11-22 | 645 | +5.2 % | 61.1 % | 13.0 % | 1.40 | +3.40 |

**5/5 days positive, +32.19 SOL on 3,626 trades.** The threshold was fixed on
11-21/22 and confirmed on 11-18/19/20. `create` events are not traded (84.5 %
have no print at 5 min). The `init_buy >= 1` filter looked strong on one day
and failed to replicate, so it is not used.

This is a 60 s post-migration pop, right-skewed (median +5 %, mean +12 %), not
a hold. The external filters (RugCheck/Helius/CabalSpy) take 2–4 s and cannot
gate the 60 s entry; a 4 s delay cuts the day-19 PnL from +6.17 to +0.58 SOL.
They can gate a 300 s hold (PF 1.48 at 4 s delay) or be recorded alongside the
fast lane. **The fast 60 s lane is deployed in paper; the design fork is
closed.**

**Exit-tail study (2026-12-02, `MIGRATE_EXIT_STUDY.md`, report-only).** Absolute
stops do not work on this lane: every level from 10 % to 50 % reduced PnL, and
the first print beyond the level gaps through it (a 20 % stop fills at a median
`−34.8 %`, a 30 % stop at `−61.7 %`). A **30 s hold** is the only exit variant
that helped: PnL statistically unchanged, PF 1.23 → 1.38 (lane entry) or
1.53 → 1.80 (first-buy entry), both tail rates down ~35–38 % on **5/5 days**
under both entry rules, and `tail40` down 9.4 → 5.3 % on **5/5 out-of-window
days** (a weaker regime: `+7.78 SOL` baseline on 4,167 trades). It is
**in-sample** (chosen from a 15/30/45 grid), so it was pre-registered as
`v4 = same lane, 30 s hold`, in its own sample, never pooled with v2/v3.

**v4 forward checkpoint (2026-12-03, 300 closed):** **+2.0565 SOL**, PF 1.92,
64.7 % wins, median +7.14 %, `tail40` **5.0 %** (15), `cat` 1.67 %. That passes
the pre-registered rule, so v4 is frozen and moves to a **live-readiness
review**. `tail40` is below v3's 10.0 % at 50 trades, but the difference is not
significant (Fisher two-sided p = 0.18); it is directionally consistent with
the archive, not independent proof. Re-marking the same exits at the Jupiter
quotes, the core cohort (quote/feed ≥ 0.8, 244 trades) is **+1.44 SOL, PF 1.63**,
so the result is not only the 55-trade quote-dip cohort that carried v3.

## Tested and negative — do not re-run as if new

1. **Exit overlays** (`EXIT_POLICY_STUDY.md`, cliff addendum in
   `QUOTE_GUARD_070_5S.md`). 94 % of catastrophic collapses complete inside one
   15 s interval, and the pre-collapse quote ratio is ~1.09. Trailing stops,
   partial TPs and faster guards cannot catch the tail; the best rule still
   lost money before costs.
2. **Entry-feature screen** (`ENTRY_FEATURE_SCREEN.md`). 21 card/history
   features, V2 for discovery and Stage A for confirmation. The features that
   separate in one sample reverse in the other; the two same-direction
   near-misses (`mcap_usd`, `entry_reference_deviation_pct`) are 63–71 %
   missing and degenerate respectively. **0 candidates.**
3. **Debot per-token snapshot** (`DEBOT_SNAPSHOTS.md`). Liquidity, holders and
   market cap are identical between catastrophic and other trades; rank and
   heatmap feeds do not join to the trades (0–1/322 overlap).
4. **Price-trace + partial TP + trailing SL + duration extension**
   (`EXIT_POLICY_STUDY.md`, 2026-12-02 addendum). The exact 10-minute rule
   (50 % at +50 %, 25 % trail, 0.50 stop, extend to 15 min while net
   profitable) loses **−26.27 SOL at 60 s freshness and −29.86 SOL at 5 s** on
   982 trades, with 47.6–50.2 % catastrophic. 58–62 % of trades have a deadline
   leg with no fresh print and are written off; the trailing stop fires only
   30/982 times. **Rejected.**
5. **Established-token short-horizon momentum**
   (`ESTABLISHED_FEASIBILITY.md`). 18 liquid established pools, 34,527
   five-minute bars, 10 variants × 5 horizons, 0.70 %/side base cost. Only
   baseline and trend reach 200 trades; both are negative at every horizon and
   the best adequately sampled gross is +0.130 %, far below the round trip.
   **Kill.**
6. **Absolute stops on the migrate lane** (`MIGRATE_EXIT_STUDY.md`). On 4,332
   replay trades over five days, every stop from 10 % to 50 % reduced PnL
   (baseline `+18.96 SOL`, best stop `+16.08`); 10–30 % also broke the 5/5
   day consistency. The first print beyond the level gaps through it: a 20 %
   stop fills at a median `−34.8 %`, a 30 % stop at `−61.7 %`. The left tail is
   an execution-liquidity property, not a threshold problem. **Rejected.**

## What the negative results say

- The fresh-launch card signal has no entry-time separator, no exit overlay and
  no gross edge. Adding another filter to it would be data dredging.
- Changing segment to established tokens removes the cliff but also removes the
  volatility that could pay the 0.8–1.4 % round trip at 5–120 minutes.
- The binding constraint is **cost versus move size**, not signal detection.
  Any reopening needs a signal whose gross move is materially larger than the
  round trip.

## What would justify reopening

One of these, with a pre-registration written **before** the data is read:

- A **different signal source** with a plausible gross move > ~1.5 % per trade
  (for example wallet-follow / copy-trading on verified KOL or smart-money
  wallets), which needs its own PIT pipeline and its own sample.
- A **materially longer horizon** (4 h–1 day) where the gross move can exceed
  the round trip, which needs 90+ days of bars and accepts a different risk
  profile (capital, drawdown, funding).
- A **measured cost model** from a funded round trip on the throwaway wallet
  (fill-vs-quote slippage is still unmeasured; only the 0.40 %/side explicit fee
  is known).

Anything else — another fresh-launch channel, another filter on the same card,
another exit tweak — is the same market segment and inherits the same cliff.

## Housekeeping

- Local repo and VPS are on the same commit; `output/`, `.env`, `config.ini`
  and Telethon sessions are not tracked. `deploy/vps.sh` moves the untracked
  parts (secrets and the paper run directory) and `docs/VPS_MIGRATION.md` is
  the host-move runbook.
- v8 is live on the VPS (oxmgr app 51): **153 closed, +1.1530 SOL, PF 5.09**
  at 2026-12-09 02:36 UTC, zero crashes. The distribution is far better than
  the pre-registered expectation, so treat it as a favourable window until the
  300-trade checkpoint (`docs/V8_CHECKPOINT_300.md`) says otherwise.
- The live question is separate and has never been measured:
  `docs/V8_LIVE_CANARY_PREREGISTRATION.md` fixes a 30-trade canary at 0.1 SOL,
  `max_open 1`, 0.15 SOL daily cap, in its own app and run directory. Nothing
  is live; `SOLANA_PRIVATE_KEY` is empty and `LIVE_TRADING_ENABLED=0` on the
  VPS.
- `src/v8_regime_monitor.py` prints the daily regime line and the
  falsification tripwires from a run directory, read-only.
- The Stage A lane command is preserved in the archive as `oxfile.stage_a.toml`
  and is not the tracked `oxfile.toml`. Do not `--resume` the old lane.
- One Telegram `getUpdates` poller at a time; none is running while parked.
