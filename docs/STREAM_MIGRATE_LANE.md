# Stream Migrate Lane — pre-registration

Status: **confirmed on 5/5 days; v4 (30 s hold) passed its pre-registered
checkpoint on 2026-12-03 and is frozen.** Paper only; no live deployment. The
last sample is `stream_migrate_v4_hold30` (300 closed trades, +2.0565 SOL).
Jupiter buy/sell quotes and Telegram lifecycle notifications are part of the
lane.

The Telegram channel is retired. This lane takes its signal from the PumpAPI
websocket instead: a token that **migrates** out of the pump.fun bonding curve
into an AMM pool. The three enrichment APIs the operator asked for (RugCheck,
Helius, CabalSpy) have **no historical state**, so they cannot be backtested;
they are captured forward by a PIT recorder and are not entry gates until they
show separation.

## 1. Why a new source

The channel lane was anchored on a card timestamp and measured negative on
every exit family (`EXIT_POLICY_STUDY.md`). The stream is a different event:
the migration itself, which happens earlier in the token's life and is
observable in the archive with no look-ahead.

## 2. Data and PIT rules

* Archive: `/mnt/HDD/PumpAPI_Replay_Zst/<day>/<hour>.jsonl.zst`, 10 days.
* The stream is time-ordered, so a trigger and its forward trades are read in
  one pass; no event after the trigger is used to decide the entry.
* Discovery days: **2026-11-21, 2026-11-22**.
* Confirmation days (out-of-sample for the threshold): **2026-11-18, 11-19,
  11-20**.
* Triggers in the last 16 minutes of an hour file are dropped, because the
  15-minute forward window would be truncated.

## 3. Trigger

`action == "migrate"`, `quoteMint == WSOL`, `pool in {meteora-damm-v2,
pump-amm}`.

Observed rate: ~80 WSOL migrations/hour (~1.3/min). The archive also contains
non-WSOL migrations — 55 of 2,105 on 2026-11-21 — quoted in another token.
Their `quoteInPool` is denominated in that token, not SOL (values up to 221M),
so a lane that skipped the quote check would read a 380k "SOL" pool as a
30+ SOL candidate. The lane must reject them. `create` events are **not**
traded: ~34/min and 84.5 % have no print at 5 minutes.

## 4. Gate (pre-registered)

`quoteInPool >= 30 SOL` at the migrate event.

This is the only stream field that separates outcomes. The other stream safety
fields are non-discriminating on migrations:

* `mintAuthority` / `freezeAuthority` are `null` for every migration.
* `tokenExtensions` is present for ~94 % of migrations; the no-extension
  subset is small and is not pre-registered as a gate.
* `tradersInvolved` is a single constant address (the migration router).

`mcapSol >= 100` is nearly collinear with the liquidity gate and is not added
separately.

## 5. Entry

* First `buy` print at or after the migrate timestamp, within **5 s**.
* Canonical notional `>= 0.01 SOL` (`canonical_quote_notional_sol`).
* Entry price = that print's `priceSol`.

Realism check on 2026-11-21: every liquidity-qualified migration printed its
first buy within **219 ms** (median 70 ms), and the migrate→first-buy price
jump was median **0.00 %** (p90 +0.23 %). The entry is not a timing artifact.

### 5.1 Live-parity quote check (2026-12-02)

The deployed lane calls Jupiter's `/order` endpoints on **every buy and every
sell** — the same requests live trading would make — so a missing route is found
in paper, not in live. `--entry-quote-required` means the position is only
counted when the buy quote resolves inside the 5 s entry window (the entry
price and timestamp stay the feed print's, so the result is still PIT). A route
that is not indexed yet is skipped as `entry_quote_unavailable` and retried on a
later print in the same window. Exit quotes are recorded after the 60 s mark but
never move the PnL, which remains the feed mark. Every attempt is appended to
`quotes.jsonl`.

Because the buy-quote requirement can drop tokens live could not buy, this is a
**new sample**: `output/paper/stream_migrate_v2_quote_gate`. The earlier
`stream_migrate_v1` run (7 closed trades, −0.0814 SOL, plus one position open at
the handover that was persisted and never resumed) is the pre-quote prefix and
is never pooled with it.

## 6. Exit

* Horizon **60 s** from entry.
* Mark = last trade at/before entry + 60 s, freshness **60 s**.
* No fresh print = **−100 %** write-off.
* Return capped at **+999 %**.
* Costs: **1.25 %/side**, notional **0.1 SOL** (same overlay as the exit
  study).

The 60 s horizon is the most robust. 300 s and 900 s are positive in aggregate
but median-negative and tail-driven; the effect is a short post-migration pop,
not a hold. In the tables, **cat** counts returns ≤ −99 % (a catastrophic
collapse, not a missing print — the entry print is always inside the 60 s
window).

## 7. Results

### Discovery (2026-11-21 / 2026-11-22), migrate, 60 s

| day | gate | n | median | win | cat | PF | PnL SOL |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 11-21 | liq ≥ 30 | 724 | +7.7 % | 64.2 % | 12.3 % | 1.76 | **+7.40** |
| 11-21 | liq < 30 | 743 | +6.9 % | 61.9 % | 10.2 % | 1.00 | −1.92 |
| 11-22 | liq ≥ 30 | 645 | +5.2 % | 61.1 % | 13.0 % | 1.40 | **+3.40** |
| 11-22 | liq < 30 | 927 | +9.0 % | 62.9 % | 10.0 % | 1.08 | −0.06 |

`init_buy >= 1` looked strong on 11-21 (PF 9.98, 69 trades) but **failed to
replicate** on 11-22 (PF 1.11, 41 trades). It is not used. This is the reason
the confirmation days matter.

### Confirmation (2026-11-18 / 11-19 / 11-20)

| day | n | median | win | cat | PF | PnL SOL |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 11-18 | 652 | +3.3 % | 58.4 % | 7.4 % | 1.94 | +8.70 |
| 11-19 | 814 | +6.4 % | 64.9 % | 10.4 % | 1.97 | +11.10 |
| 11-20 | 791 | +4.0 % | 58.3 % | 18.8 % | 1.18 | +1.59 |
| **3-day** | **2257** | **+5.1 %** | **60.7 %** | **12.5 %** | **1.62** | **+21.39** |

**All five days are positive** at 60 s: +8.70, +11.10, +1.59, +7.40, +3.40
SOL, **+32.19 SOL total on 3,626 trades**. The threshold was fixed on
11-21/22 and the confirmation days were read once, so this is a genuine
out-of-sample check, not a re-fit.

Caveat: the PnL is right-skewed (median +5.1 %, mean +12.2 %). It is a
60 s post-migration pop, not a hold. The 300 s and 900 s cells are positive in
aggregate but median-negative and tail-driven.

### Latency grid (2026-11-19, liq ≥ 30)

Entry at the first BUY at/after `trigger + delay` (within delay + 1 s), exit
as above. This prices the cost of running RugCheck/Helius/CabalSpy before the
fill.

| delay | 60 s PF | 60 s PnL | 300 s PF | 300 s PnL |
| ---: | ---: | ---: | ---: | ---: |
| 0 ms | 1.53 | +6.17 | 1.78 | +20.31 |
| 2 s | 1.33 | +2.74 | 1.65 | +14.54 |
| 4 s | 1.23 | +0.58 | 1.48 | +4.85 |

A 4 s enrichment delay nearly erases the 60 s scalp (+6.17 → +0.58 SOL) but a
300 s hold still clears costs (PF 1.48). The sample shrinks with delay
(953 → 420) because the test requires a print inside a 1 s window; live would
take the next quote, so the count would be higher and the price similar.

## 8. External filters — forward recorder

RugCheck, Helius and CabalSpy expose only current state. There is no way to
reconstruct their values at a past migration, so a backtest of these filters
would be look-ahead. The recorder is the only honest evaluation.

At every migrate trigger (before the gate, so the sample is not selected), the
recorder captures:

| source | fields |
| --- | --- |
| RugCheck `/v1/tokens/{mint}/report` | `score`, `score_normalised`, `lpLockedPct`, `totalHolders`, `topHolders` concentration, `risks[].level` |
| Helius RPC | `getAsset` authorities/mutable, `getTokenLargestAccounts` concentration |
| CabalSpy `/v1/tokens/{mint}/stats` | smart/KOL/whale holder count, net flow, bundle flag |

Each record is written as one JSONL row with `mint`, `trigger_ts`, the
snapshot, per-source latency, and an `error` field. The forward return is
joined from the same stream pass. The recorder never trades and never gates.

Once a filter shows a stable split on the recorded sample, it becomes a
separate pre-registration, not a silent edit to this gate.

### Latency constraint

Measured on 2026-12-02 against a live mint:

| source | call | latency |
| --- | --- | ---: |
| Helius | `getAsset` | ~460 ms |
| Helius | `getTokenLargestAccounts` | ~1.4 s (sometimes overloaded) |
| RugCheck | `/v1/tokens/{mint}/report` | 0.45–2.2 s |
| CabalSpy | `/v1/tokens/stats` | ~4.3 s |

The 60 s edge needs the fill ~70 ms after the migration. A sequential
enrichment costs 4–6 s, which pushes the entry past the pop. So the external
APIs **cannot gate the 60 s entry**. They can only (a) be recorded alongside
the trade, or (b) gate a longer horizon where a few seconds of latency is a
small fraction of the hold. Any filter that must run before entry needs a
separate pre-registration with its own latency budget.

This is the main open question for the operator: keep the fast stream gate and
use the APIs as a research overlay, or move to a longer hold so the APIs can
act as a real gate. The archive can price the first; only the forward recorder
can price the second.

## 9. Verdict and design fork

The stream gate is the **first positive, replicating cell in the project**:
5/5 days, 3,626 trades, PF 1.18–1.97 (≥ 1.40 on four of five days),
+32.19 SOL net.

But the operator's request — gate the entry on RugCheck/Helius/CabalSpy —
collides with the edge's timing. The 60 s scalp needs the fill within
milliseconds; the APIs take 2–4 s. Two honest designs:

1. **Fast 60 s lane, APIs recorded.** Enter on the stream gate alone; snapshot
   the three APIs on every candidate (including rejects) for later analysis.
   This trades the validated edge and builds the filter dataset.
2. **Filtered 5 min lane.** Fire the APIs at the trigger, enter ~4 s later if
   they pass, hold 300 s. Backtested at a 4 s delay: PF 1.48, +4.85 SOL on
   11-19. Weaker evidence, and the filters themselves are still unvalidated,
   so they must be recorded before they gate.

Recommendation: **design 1 first** — it is the only design that both trades a
confirmed edge and collects the data needed to justify the filters. Design 2
is a separate pre-registration once the recorder shows a stable split.

**Decision and deployment:** design 1 was chosen and is running in paper on the
VPS (2026-12-02). CabalSpy is sampled out until a key/credit budget is set;
RugCheck (keyless) and Helius are recorded on every migration.

## 10. Lane

* Rule id: `scanner_pumpfun_amm_migrate_liquidity_v1`.
* Paper only. No signing, no broadcast.
* Own recovery snapshot and sample. Never pooled with the frozen lane, TP50,
  quote-guard, V2, Stage A or `pumpfun_jupiter_compound_v1`.
* Live would require `--mode live` **and** `LIVE_TRADING_ENABLED=1`, and the
  operator runs `--execute`; the assistant never signs or broadcasts.

### Samples

| Run directory | Entry rule | Status |
|---|---|---|
| `stream_migrate_v1` | stream gate, no quote requirement | pre-quote prefix, 7 closed, never pooled |
| `stream_migrate_v2_quote_gate` | + mandatory buy quote, retry in window, roundtrip audit | frozen at 33 closed, +0.1491 SOL |
| `stream_migrate_v3_quote_guard` | v2 + impact ceiling and price-gap guard | checkpoint at 50 closed, −0.0731 SOL, stopped 15:30 UTC |
| `stream_migrate_v4_hold30` | v3 + 30 s hold instead of 60 s | **checkpoint passed**: 300 closed, +2.0565 SOL, PF 1.92, `tail40` 5.0 %; frozen 2026-12-03 |

**v3 pre-registration (2026-12-02, before the first trade).** The signal,
liquidity gate, entry window, size, fee, 60 s horizon, freshness rule and PnL
source are unchanged. Only quote acceptance is stricter:

1. **Impact ceiling** — reject when the buy quote's own
   `price_impact_pct <= -25`. A 0.1 SOL order in a ≥ 30 SOL pool should not
   show double-digit impact; `-100 %` means the route is economically void.
2. **Price sanity** — reject when the buy quote price is more than `3x` or less
   than `1/3x` the feed print. This catches a route to a stale or different
   market; it is not a return filter.
3. **Retry** — an unavailable route is retried every 400 ms inside the 5 s
   window; a guard rejection is definitive and drops the candidate. Rejections
   are counted separately as `entry_quote_impact` and `entry_quote_price_gap`.
4. **Roundtrip stays observational** — the exact raw token amount from the buy
   quote is sell-quoted at entry, but it never gates the entry (a second
   round-trip would add latency and change the timing).

v2 remains the pre-guard reference. Its 33 trades are never pooled with v3.

**v3 checkpoint (2026-12-02 15:30 UTC, 50 trades).** Stopped at the
pre-registered size: **−0.0731 SOL**, 56.0 % wins, median +5.06 %, PF 0.86.
The loss is entirely five trades at or below −40 % (sum −0.3510 SOL); the other
45 trades are **+0.2778 SOL**. Quote-to-quote, the core cohort (quote/feed
≥ 0.8, n=43) is **−0.2019 SOL**, while the seven low-ratio entries contribute
**+0.7040 SOL** — a quote-delay dip, not a repeatable edge. Do not deploy live
on this evidence.

**Exit-tail study (done 2026-12-02, report-only).** The entry guard did not
address the left tail, so the follow-up tested intra-horizon exits on the
five-day archive — see [`MIGRATE_EXIT_STUDY.md`](MIGRATE_EXIT_STUDY.md). Result:
**no absolute stop helps** (every level reduced PnL; a 20 % stop fills at a
median −34.8 %, a 30 % stop at −61.7 %), so **v4 must not be a stop**. A **30 s
hold** is the only variant that helped: PnL statistically unchanged, both tail
rates down ~35–38 % on 5/5 days under both entry rules, and `tail40` down on
5/5 out-of-window days. It is in-sample; a
forward test would be `v4 = same lane, 30 s hold`, pre-registered separately and
never pooled with v2 or v3. No threshold is fixed here.

**v4 pre-registration (2026-12-02, before the first trade).** Everything from v3
is unchanged — signal, liquidity gate, entry window, `0.01 SOL` minimum entry
notional, `0.1 SOL` size, `1.25 %`/side fee, `60 s` freshness rule, mandatory buy
quote with the `25 %` impact ceiling and `3x` price-gap guard, observational
roundtrip, `--max-open 10`, PnL source. **The only change is the exit horizon:
30 s instead of 60 s** (`--horizon-s 30`). The mark is still the last print at or
before `entry + 30 s`; a print older than the freshness rule is a write-off; the
sell is still quoted for the parity audit; nothing is force-closed.

The point of the sample is the tail, not the mean: the archive found the 30 s
hold leaves PnL within noise of 60 s but cuts `tail40` by ~35–45 %. The 30 s
point was chosen in-sample, so this is the forward test.

The checkpoint and decision rule are fixed now:

- **sample**: `output/paper/stream_migrate_v4_hold30`, 10 SOL paper ledger,
  default sizing. Same rule id, distinct run directory.
- **checkpoint**: **300 closed trades**, or 72 h after start if fewer arrive
  first. At the v3 rate (16.3 trades/h) 300 is about 19 h. There is no other
  stopping point.
- **primary endpoint**: `tail40` — the share of closed trades with a net return
  at or below −40 %. Reference points: 16.9 % (archive lane), 15.8 % (archive
  first-buy), 12.4 % (v3's 50 trades).
- **promote to a live-readiness review only if** `tail40 <= 12.0 %` **and**
  PnL > 0 **and** PF ≥ 1.20.
- **reject if** `tail40 >= 17.0 %` **or** PnL < 0 at the checkpoint.
- **extend once, to 600 trades**, only if `12.0 % < tail40 < 17.0 %` and
  PnL ≥ 0. No further extension.
- `cat`, win rate, median and PF are reported but only `tail40`/PnL/PF decide.
  Progress messages from the lane are descriptive, not decision points.
- v4 is never pooled with v1, v2, v3 or the archive. v3 stays frozen at 50.

**v4 checkpoint (2026-12-03 20:53 UTC, 300 closed).** The 300th trade closed at
20:53:47 UTC and the lane was stopped at 21:53 UTC with 306 closed. The first
300 closes are the decision sample; the six later trades (+0.0206 SOL) are
descriptive only and are excluded.

| metric | v4 checkpoint | rule |
| --- | ---: | --- |
| closed | 300 | 300 |
| PnL | **+2.0565 SOL** | > 0 |
| PF | **1.92** | ≥ 1.20 |
| `tail40` | **5.0 %** (15) | ≤ 12.0 % |
| `cat` | 1.67 % (5) | report only |
| win | 64.7 % | report only |
| median / mean | +7.14 % / +9.56 % | report only |
| p10 / p90 | −17.95 % / +36.61 % | report only |
| worst / best | −100 % / +797.4 % | report only |

**The pre-registered rule passes on all three conditions**, so v4 moves to a
live-readiness review. It is **not** authorised for live trading.

- Per day: 12-02 58 trades, +0.3012 SOL, `tail40` 3.4 %; 12-03 242 trades,
  +1.7552 SOL, `tail40` 5.4 %. Both days positive and below the 12 % bar.
- All 300 exits are `horizon` at exactly 30.0 s. Entry delay median 85 ms,
  p90 896 ms, max 3,200 ms; liquidity 31.7–98.2 SOL.
- The 15 trades at or below −40 % sum to **−1.2594 SOL**; the other 285 sum to
  **+3.3159 SOL**. All 15 are real prints: five collapsed to ~1e-11 SOL (the
  −100 % marks), the rest fell 40–96 %. No freshness write-offs; nothing was
  force-closed.
- Quote audit (full 306-trade run): entry 510 ok / 81 `quote_not_ready` retries,
  `roundtrip` 306/306, `exit` 306/306. Skips: 2,185 liquidity/pool, 205
  non-WSOL, 184 impact guard, 17 price-gap guard, 5 entry-window expiry. Ten
  Telegram sends failed (timeouts / connect errors) and are best-effort only;
  the lane did not restart.
- **Interpretation.** `tail40` 5.0 % is below v3's 10.0 % at 50 trades, but the
  difference is **not significant** (Fisher two-sided p = 0.18). The forward
  sample is directionally consistent with the archive, not proof of the tail cut
  on its own. Live `cat` (1.7 %) is far below the archive's 7.9 %, so `tail40`
  remains the only live-to-archive comparable tail metric.
- **Quote parity.** Re-marking the same 300 exits at the Jupiter entry/exit quote
  prices gives +5.2133 SOL, but 55 entries quoted at ≤ 0.8× the feed print
  contribute +3.87 SOL of it — the same quote-dip cohort that carried v3.
  Excluding them, the 244-entry core is **+1.4398 SOL (PF 1.63)** quote-marked
  vs +1.7782 SOL feed-marked, `tail40` 5.3 %. The core stays positive, so the
  paper result is not purely a quote artifact; the live case should be read from
  the core cohort, not the +5.21 headline.

**Live readiness (2026-12-03, report-only).** The promotion is to a review, not
to live. [`LIVE_READINESS_REVIEW.md`](LIVE_READINESS_REVIEW.md) records the gap
list — the lane has no live path, and the existing `LiveQuoteProvider` would buy
inside the quote before the v3 guard runs — the minimum
prepare/guard/execute adapter, and a proposed 0.02 SOL canary pre-registration.
No keys are read and nothing is signed.

## 11. Running it

Paper is the default. Live is a separate, double opt-in path described in
[§11.1](#111-live-execution-paper-first-adapter); it is not enabled by the
deployed app.

```bash
env PYTHONPATH=src .venv/bin/python src/stream_migrate_lane.py \
  --run-dir output/paper/stream_migrate_v1 \
  --min-liquidity-sol 30 --horizon-s 60 --notional-sol 0.1 --fee 0.0125
```

* `--record-filters` (default on) snapshots RugCheck/Helius/CabalSpy for every
  migration **before** the gate. CabalSpy bills **10 credits per token call**
  (`x-credits-charged`), so `--cabalspy-sample 0.1` records it on 10 % of
  migrations while RugCheck and Helius (free) are recorded on all of them.
  `--record-min-liquidity-sol` (for example 30) narrows the whole sample, and
  `--no-record-filters` turns recording off entirely. `summary.json` reports
  `filter_credits_spent` and `cabalspy_calls` so spend is auditable.
* Only **WSOL-quoted** migrations pass the gate. A non-WSOL `quoteInPool` is
  not a SOL amount, so it is recorded for research but skipped as
  `non_wsol_quote`; it can never enter.
* Output in the run directory: `trades.jsonl`, `filters.jsonl`, `quotes.jsonl`,
  `state.json`, `summary.json`. Each closed trade carries `entry_out_amount`
  (the raw token amount the buy quote returned), so it reconciles exactly with
  the `roundtrip` and `exit` rows in `quotes.jsonl`. Live runs additionally
  write `intents.jsonl` and hold `lane.lock`.
* Quote checks (default on): `--entry-quote-required` skips an entry when the
  Jupiter buy route cannot be built; `--no-entry-quote-required` only records
  the route. `--quote-slippage-bps 50 --quote-max-slippage-bps 1000` mirror the
  live ladder. An unavailable buy quote is retried every 400 ms while the entry
  window is open, so a mint Jupiter has not indexed yet is not dropped on the
  first `quote_not_ready`; a guard rejection is definitive and drops the
  candidate. Every entry is also **round-tripped**: the exact raw token
  amount returned by the buy quote is sell-quoted immediately, which is the
  live-parity check that a freshly bought position can be exited. Exits
  sell-quote the same raw amount, falling back to a sized quote only when the
  entry route never resolved. `summary.json` reports per-side `quotes_ok` /
  `quotes_failed` for `entry`, `roundtrip` and `exit`.
* v3 guards (off by default so old samples replay unchanged):
  `--max-entry-price-impact-pct 25` rejects a buy route at or beyond −25 %
  impact, and `--max-entry-price-gap 3` rejects a quote more than 3× away from
  the feed print. Rejections increment `entry_quote_impact` /
  `entry_quote_price_gap` and never open a position.
* The paper account is a cash ledger: `starting_sol` (default 10 SOL) plus
  realised PnL minus the notional of open positions. Open/close cards show the
  balance before and after the fill, and the startup/stop cards show the
  current cash and starting balance.
* Telegram notifications (default on) fire on start, pause/resume, open, close
  and stop. They use `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` and are
  best-effort: an outage never stops the lane. `--no-notify` disables them.
* `SIGUSR1` pauses/resumes **new entries** (open positions still mark and
  close) and sends a notification. `SIGTERM` stops cleanly and persists open
  positions.
* A restart resumes open positions from `state.json` and de-duplicates trades
  by `(mint, entry_ts)`. A clean stop does **not** force-close open positions —
  a shutdown is not a market event — so they resume on the next start.
* `--max-seconds 120` is a bounded smoke test. A 90 s smoke run on 2026-12-02
  connected, survived a keepalive reconnect and shut down cleanly; that window
  happened to contain zero migrations. A 240 s run the same day saw 6
  migrations, took 1 entry (liq 67.4 SOL, 476 ms delay) and closed it at
  +16.2 % (+0.0133 SOL), recording 6 RugCheck/Helius rows with CabalSpy
  sampled out.
* Paper never signs or broadcasts.

### 11.1 Live execution (paper-first adapter)

The adapter exists in `paper_bot.execution` and the lane, but **live is not
enabled** in `oxfile.toml` and no canary is pre-registered. It requires all
three of `--mode live`, `--execute` and `LIVE_TRADING_ENABLED=1`; any one
missing refuses to start. Paper mode does not construct a signer.

```bash
env PYTHONPATH=src .venv/bin/python src/stream_migrate_lane.py \
  --mode live --execute \
  --run-dir output/live/stream_migrate_v4_hold30 \
  --min-liquidity-sol 30 --horizon-s 30 --notional-sol 0.02 \
  --max-entry-price-impact-pct 25 --max-entry-price-gap 3 \
  --live-max-notional-sol 0.02 --live-min-sol-reserve 0.05 \
  --live-max-daily-loss-sol 0.05 \
  --live-slippage-bps 50 --live-max-slippage-bps 100
```

* Entry is `prepare → guard → execute`. `prepare_buy` builds an unsigned
  Jupiter order; the existing v3 impact/price-gap guard runs on that quote; only
  then is the order signed and broadcast. A rejected guard costs one quote and
  no SOL.
* Only `quote_not_ready` is retried inside the entry window (400 ms). A guard
  rejection, an order error or an ambiguous broadcast drops the candidate.
* Before every entry the wallet balance is read over RPC and must stay above
  `--live-min-sol-reserve`. `max_open`, the per-trade notional cap and the daily
  realised-loss cap also apply.
* `intents.jsonl` records `prepared → broadcast → confirmed / failed /
  unknown`, with the locally computed signature written **before**
  `POST /execute`. A timeout is reconciled through `getSignatureStatuses`; if
  the outcome is still unknown, new entries are blocked rather than retried.
* The exit at the horizon sells the exact raw `entry_out_amount` through
  `prepare_sell_raw`, not a float token size. PnL is `(exit − exit_fee) −
  (entry + entry_fee)` from the executed amounts; the paper 1.25 %/side overlay
  is not applied. Fees come from `getTransaction.meta.fee` (priority fee
  included) and a failed lookup sets `fees_known=false` rather than counting
  zero. Failed exits retry every `--live-close-retry-s` (default 5 s) while the
  position is known.
* Every fill records `sign_ms` and `broadcast_ms` beside the quote
  `latency_ms`, and the intent journal stores the same, so order → signed →
  broadcast latency is separable from feed → quote latency.
* `flock` on `lane.lock` refuses a second process on the same run directory.
  On restart, confirmed entries/exits are recovered from the journal; any
  unresolved broadcast blocks entries until the wallet is reconciled.
* `SIGTERM` runs a bounded close-only pass (`--live-close-on-stop`, default on,
  `--live-stop-close-s` default 30 s) before shutting down. A position it
  cannot sell — or any unresolved broadcast — is persisted and resumed on the
  next start; `--no-live-close-on-stop` keeps the old persist-only behaviour.
* `--live-reconcile-interval-s` (default 300 s) compares the chain balance with
  the process ledger (start balance ± realised fills − open entry costs). Drift
  beyond `--live-wallet-drift-sol` (default 0.05 SOL) blocks new entries and
  sends an alert; the block clears when the drift returns inside tolerance.
  Token-account rent and a Jito tip are not part of the executed swap amount,
  so a small unexplained drift is expected.
* `summary.json` reports `mode` and `live_blocked_reason`. Open/close cards use
  the wallet balance before/after the executed fill.

## 12. Deployment log

* **2026-12-02 07:13 UTC** — first paper run on the VPS. It traded 8 times
  before the WSOL-quote check was wired in; one of those (`Gwbg57Tz…`) was a
  non-WSOL pool (quote `pump-amm` with a 380k `quoteInPool`). The prefix is
  archived as `output/paper/stream_migrate_v1_20261202_prefix_bug` and is
  **diagnostic only, never pooled** with the official sample.
* **2026-12-02 07:40 UTC** — official sample restarted clean in
  `output/paper/stream_migrate_v1` with `quoteMint == WSOL` enforced. CabalSpy
  sampled out (`--cabalspy-sample 0`), RugCheck + Helius recorded on every
  migration.
* **2026-12-02 07:53 UTC** — handed over to oxmgr. The lane is the managed app
  `stream-migrate` (ID 37) from `oxfile.toml`; the retired `paper-bot` (ID 36)
  stays stopped and its definition is archived in
  `oxfile.paper-bot.retired.toml`. Operate the lane with
  `oxmgr status stream-migrate`, `oxmgr logs stream-migrate -f`,
  `oxmgr restart stream-migrate`, and `oxmgr apply ./oxfile.toml`
  (idempotent). Logs go to `~/.local/share/oxmgr/logs/stream-migrate.log`.
  The handover resumed 0 open positions and 4 closed trades, so the sample
  continued without a forced close.
* **2026-12-02 08:28 UTC** — live-parity update. Entries now require a Jupiter
  buy quote and exits are sell-quoted, both recorded in `quotes.jsonl`; Telegram
  notifications cover start/pause/open/close/stop. The deployed sample moved to
  `output/paper/stream_migrate_v2_quote_gate` because the quote gate can drop
  entries. The `stream_migrate_v1` run (7 closed trades, −0.0814 SOL, plus one
  position open at the handover that was persisted and never resumed) is kept as
  the pre-quote prefix (diagnostic, never pooled). A 120 s local smoke run
  connected cleanly and saw 6 migrations (5 below the gate, 1 non-WSOL); no
  candidate entry, so no quote rows were written. A direct Jupiter check on two
  traded mints resolved both the buy and the sell route at 50 bps. SIGUSR1 was
  exercised on the deployed process: `paused`/`resumed` were logged and the
  notification was queued.
* **2026-12-02 08:33 UTC** — the first deployed quote-gated trade
  (`nB56adVr…`) exposed a sizing bug: the **entry quote** was built from the
  feed print's notional instead of the 0.1 SOL order, producing a 2,823 SOL
  quote. The trade's PnL was unaffected (feed mark, 0.1 SOL notional) and the
  exit quote was the correct size. The bug is fixed and pinned by a test. The
  affected directory (1 closed trade plus 1 position persisted open at the
  handover) is archived as
  `output/paper/stream_migrate_v2_quote_gate_20261202_quote_size_bug`
  (diagnostic, never pooled); the official v2 sample restarted empty after the
  fix.
* **2026-12-02 12:07 UTC** — first read of the official v2 sample: **27 closed,
  0 open**, 16 wins / 11 losses, **+0.1577 SOL**, win rate 59.3 %, median
  +7.53 %, profit factor 4.39, no catastrophic exits. All 27 exits were
  `horizon`; entry delay median 113 ms (max 2,742 ms) and liquidity 52.5–72.9
  SOL. Entry quotes: 28 ok / 3 failed (all `quote_not_ready`, mints Jupiter had
  not indexed yet); exit quotes 27/27 ok. The quote-gated sample is therefore
  live-tradable in shape, but three changes shipped after this read: entry
  quotes retry inside the 5 s window, every entry is sell-quoted with the exact
  raw token amount (`roundtrip`), and the Telegram cards show a cash balance
  before/after each fill. By the deploy 15 minutes later the sample had 32
  closed, 0 open, **+0.1270 SOL** (56.3 % wins), still positive.
* **Quote-price parity caveat (same read)** — the entry quote price matched the
  feed print for most trades (median ratio 1.007, p90 1.042), but 6 of 27
  quotes landed below 0.8× the feed print and one at 0.083×. Those are
  fresh-migration moves or a mispriced route, so the paper PnL (feed print) and
  the live fill (Jupiter route) can differ materially on individual trades.
  Re-marking the same exits at the entry quote gave +1.59 SOL, but that number
  is dominated by the 0.083× outlier and is **not** a live estimate. A
  pre-registered price-deviation guard is the next decision before any live
  sizing; it is not added to the frozen sample. One trade in the 32
  (`pDbo8mf7…`) also returned a buy route with `price_impact = −100 %` that the
  lane accepted, so an impact ceiling is part of the same v3 decision. The new
  `roundtrip` row sell-quotes every entry and makes such an unsellable route
  visible without changing the paper PnL.
* **2026-12-02 12:27 UTC** — v2 frozen at **33 closed, 0 open, +0.1491 SOL**
  (57.6 % wins, PF 2.48) and archived as the pre-guard reference. v3
  (`stream_migrate_v3_quote_guard`) starts from zero with the impact ceiling
  (`--max-entry-price-impact-pct 25`) and price-gap guard
  (`--max-entry-price-gap 3`) pre-registered above. Same signal, gate, size,
  fee, horizon and PnL source; only quote acceptance changed. The v2 directory
  is kept in place with a `NOTE.md` and is never pooled with v3.
* **2026-12-02 12:30 UTC** — first v3 trade (`7j1cwBLU…`). Entry quote passed
  the guard at **−2.22 %** impact and 1.014× the feed print; the roundtrip
  sell-quoted the exact **238,237,290,268 raw tokens** from the buy quote and
  recovered **0.9885×** of the 0.1 SOL notional. The 60 s exit used the same raw
  amount, quoted in 127 ms, and closed **+3.7 % / +0.0012 SOL**. v3 summary
  config shows `max_entry_price_impact_pct = 25`, `max_entry_price_gap = 3`.
* **2026-12-02 15:30 UTC** — v3 stopped at its pre-registered 50-trade
  checkpoint: **50 closed, 0 open, −0.0731 SOL**, 56.0 % wins, median +5.06 %,
  PF 0.86. Five trades at or below −40 % sum to **−0.3510 SOL**; the other 45
  are **+0.2778 SOL**. Quote-to-quote, core (quote/feed ≥ 0.8) is −0.2019 SOL
  and the seven low-ratio entries are +0.7040 SOL (quote-delay dips). The
  `NOTE.md` in the run directory records the verdict. **No live deployment on
  this evidence.** The exit-tail study is now done (`MIGRATE_EXIT_STUDY.md`):
  no stop is worth a v4; a 30 s hold is the only surviving candidate and would
  need its own pre-registration.
* **2026-12-02 12:44 UTC** — the guard made its first rejection
  (`D7U1rvTb…`, `entry_quote_impact`) and dropped the candidate after one
  quote, so the retry loop no longer burns eight requests on a void route.
  `entry_out_amount` is now persisted on closed trades: `9cR9ZDLU…` recorded
  **219,319,259,275** raw tokens, and both its `roundtrip` and `exit` rows
  quoted that exact amount. That trade also shows the parity cost v3 exists to
  measure: it passed at **−18.2 %** impact, the feed mark was **+7.1 %**, but
  the buy quote priced the token 1.085× the feed print, so the same exit at the
  quote entry is about **−1.3 %** before fees. No threshold change; v3 keeps
  collecting the quote/feed ratio and roundtrip recovery.
* **2026-12-02 19:00 UTC** — **v4 started in paper** in
  `output/paper/stream_migrate_v4_hold30` (oxmgr app ID 41). Pre-registration
  committed as `6526de0` before the first entry. `state.json` shows
  `horizon_ms = 30000`, `freshness_ms = 60000`, the v3 entry guards, 10 SOL
  ledger, 0 closed, 0 open. The checkpoint is 300 closed trades or 72 h from
  start (current deadline 2026-12-05 19:00 UTC).
* **2026-12-03 06:40 UTC** — **v4 interim (descriptive, not a decision point).**
  123 closed, **+0.6003 SOL**, PF 1.67, 62.6 % wins, median +6.97 %,
  `tail40` **4.1 %** (5 trades), `cat` 0.8 %, p10 −19.5 %, balance
  10.6003 SOL. The v3 live sample at 50 was `tail40` 10.0 %. The worst trade is
  a genuine print collapse (−100 %, entry 1.6e-6 → exit 7.7e-11), not a
  write-off. All 123 exits are `horizon` at exactly 30 s; 205 entry quotes,
  123/123 roundtrip and exit quotes OK; 0 Telegram failures, 0 restarts.
  Continue to the 300-trade checkpoint.
* **2026-12-03 20:53 UTC** — **v4 checkpoint reached** (300th close at
  20:53:47 UTC). The lane kept running while the sample was audited and was
  stopped at **21:53 UTC with 306 closed, 0 open, +2.0771 SOL**. The decision
  sample is the first 300 closes: **+2.0565 SOL**, PF **1.92**, 64.7 % wins,
  median +7.14 %, `tail40` **5.0 %** (15), `cat` 1.67 % (5), p10 −17.95 %,
  worst −100 %, best +797.4 %. The rule passes (`tail40` ≤ 12 %, PnL > 0,
  PF ≥ 1.20); the sample is frozen and moves to a live-readiness review, not
  to live. The six post-checkpoint trades (+0.0206 SOL) are descriptive only.
  Quote-marked parity and the core/low-ratio split are in section 10. Telegram
  had ten best-effort send failures in the later part of the run; the lane
  itself did not restart.
* **2026-12-03 23:18–23:25 UTC (host clock)** — **paper smoke of the live
  adapter on the VPS**, paper mode only, `--no-record-filters --no-notify`.
  The 120 s run at the v4 gate (`--min-liquidity-sol 30`) connected, recorded
  one non-WSOL skip and shut down cleanly with no candidate. A 240 s run with
  the gate relaxed to 0 took two entries and one horizon exit
  (+0.0008 SOL), and rejected three entries on `entry_quote_impact`; all
  quote/exit paths and the clean `SIGTERM` shutdown worked. Throwaway
  directories `output/paper/smoke_20261204_adapter*` are diagnostic and never
  pooled. Live was not enabled: the host `.env` has no `LIVE_TRADING_ENABLED=1`
  and no `SOLANA_PRIVATE_KEY`.
* **2026-12-03 23:36 UTC (host clock)** — **fresh forward paper run started**
  in `output/paper/stream_migrate_v4_hold30_forward_20261204` (oxmgr app 42).
  The frozen `stream_migrate_v4_hold30` directory is left untouched at 306
  trades / 300-trade checkpoint. The forward run uses the identical v4 config
  (30 SOL gate, 30 s hold, v3 guards, 0.1 SOL, fee 1.25 %/side, `--notify`,
  CabalSpy sampled out) and starts from zero. It is diagnostic and is never
  pooled with the frozen sample. `summary.json` reports `mode: paper`; no key
  was read and nothing was signed or broadcast.
* **2026-12-04 07:00 UTC (host clock)** — **forward paper validation failed and
  was stopped.** The run closed **86 trades, 0 open, −0.5040 SOL**, PF
  **0.561**, win rate 53.5 %, `tail40` **9.3 %** (8), catastrophic 2.33 % (2),
  p10 −38.7 %. The loss is concentrated in `meteora-damm-v2` (13 trades,
  −0.3392 SOL, 15.4 % wins) while `pump-amm` was roughly flat (73 trades,
  −0.1647 SOL). The 05:00 UTC hour alone was −0.4691 SOL from 15 trades,
  including two genuine −100 % collapses (exit ≈ 4e-11) and a −87 %/−74 %
  cluster. This is outside the frozen sample's range (worst rolling 86-trade
  window −0.0539 SOL; worst 13-trade `meteora` window −0.291 SOL). The paper
  code path was diffed against `5d8453f` and is identical apart from live-only
  branches; no threshold, size, guard or exit changed. The directory has a
  `NOTE.md` and is **never pooled** with the frozen 300. The app is stopped;
  frozen v4 remains 306 trades / +2.0771 SOL.
* **2026-12-04 07:08 UTC (host clock)** — **second forward paper run started**
  in `output/paper/stream_migrate_v4_hold30_forward_20261204b` (oxmgr app 44),
  at the user's request, with the identical v4 config: 30 SOL gate, 5 s window,
  30 s hold, v3 guards, 0.1 SOL, 1.25 %/side, Jupiter buy and sell quoting
  (`--quote-checks --entry-quote-required`), `--notify`, CabalSpy sampled out.
  It starts from zero in a new directory; the closed failed sample and the
  frozen 300 are untouched. Paper only; no key is read and nothing is signed
  or broadcast.
* **2026-12-04 08:29 UTC (host clock)** — **second forward run stopped at 8
  closed, −0.2225 SOL, 2 wins.** Its Meteora clone cohort lost −0.2189 SOL over
  5 trades, including one −100 %; its 3 `pump-amm` trades were −0.0036 SOL. A
  five-hour archive replay (03:00–08:00 UTC, 529 migrations, 81 gate passes, 73
  entries) reproduced **every trade common to the paper runs exactly**.
  Signal-only was +0.6649 SOL, PF 1.73, `tail40` 9.6 %; but **+0.9719 SOL is one
  stale-print artifact** (`14Vt4eAF`: entry print `7.10e-7`, Jupiter quote
  `4.64e-5` 0.6 s later, 65×; the gap guard rejected it), and without it the
  replay is **−0.3069 SOL**. The executable paper set lost **−0.5564 SOL over
  44 trades**. The raw hours are kept on the VPS at
  `/home/mdev/pumpapi_replay/2026-12-04` (2.6 GB), result at
  `/home/mdev/replay_out/hours03_07.json`.
* **2026-12-04 08:29 UTC (host clock)** — **v5 `pump-amm`-only paper sample
  started** in `output/paper/stream_migrate_v5_pumpamm_20261204` (oxmgr app 46),
  after the pre-registration commit. Same v4 config and Jupiter quoting, with
  `--allowed-pools pump-amm`; fresh directory, 0 closed/0 open. The startup
  message shows the venue line. Paper only; no key is read and nothing is
  signed or broadcast.
* **2026-12-04** — **v5 `pump-amm`-only variant pre-registered** in
  [`V5_PUMPAMM_PREREGISTRATION.md`](V5_PUMPAMM_PREREGISTRATION.md), before its
  first trade. It keeps every v4 rule and only sets `--allowed-pools pump-amm`;
  new run directory `output/paper/stream_migrate_v5_pumpamm_20261204`; 300-trade
  checkpoint; never pooled.
* **2026-12-06** — **v5 closed its 300-trade checkpoint and passed**:
  **+0.8077 SOL, PF 1.373, `tail40` 4.00 %**, win 59.3 %, zero forced closes
  (300/300 horizon exits); median +6.31 %, p10 −18.93 %, p90 +29.78 %. The
  lane was stopped at 301 closed trades and the v5 rule is frozen. The sample is
  split cleanly by trigger→fill delay: **≤150 ms = 214 trades, +1.0633 SOL,
  66.8 % wins**; **>150 ms = 86 trades, −0.2556 SOL, 40.7 % wins**.
* **2026-12-06** — **v6 entry-deadline variant pre-registered and started** in
  [`V6_ENTRY_DEADLINE_PREREGISTRATION.md`](V6_ENTRY_DEADLINE_PREREGISTRATION.md),
  before its first trade. It keeps every v5 rule and only sets
  `--entry-deadline-ms 150` (the first BUY print must arrive within 150 ms of
  the trigger; the 5 s quote window is unchanged); new run directory
  `output/paper/stream_migrate_v6_deadline150_20261206b`; 300-trade
  checkpoint; never pooled. Known risk recorded up front: the gate loses the
  late +999 % jackpots that carried 2026-08-09. The first v6 directory
  `..._20261206` is **aborted**: deploying `--entry-window-ms 150` alone also
  capped the quote, so a 250 ms tick expired the pending entry before Jupiter
  returned (~220–250 ms) and it took one trade in 40 minutes (71 ms delay,
  +10.4 %). That directory has a `NOTE.md` and is never pooled; the corrected
  build gates the print (`--entry-deadline-ms 150`) and keeps a 5 s quote
  window.
* **2026-12-06** — **v6 stopped by decision at 63 of 300 trades**, no edge
  verdict: **−0.2841 SOL, PF 0.52, win 57.1 %**, three trades (−87 %, −77 %,
  −61 %) = −0.226 SOL of the loss. The 150 ms gate itself worked (all fills
  0–105 ms). Frozen at 63, never extended, never pooled.
* **2026-12-06** — **v7 (50/50 exit) dropped before deployment.** On 2,149
  matched pump-amm trades, **0 of the 45 trades down ≥60 % at 30 s are back to
  ≥0 by 300 s** (median −87.6 %); on that cohort 50/50 is −0.037 SOL worse
  than the 30 s exit. See [`EXIT_HORIZON_UPSIDE.md`](EXIT_HORIZON_UPSIDE.md)
  and [`V7_PARTIAL_EXIT_PREREGISTRATION.md`](V7_PARTIAL_EXIT_PREREGISTRATION.md).
* **2026-12-06** — **v8 first-print gate pre-registered and started** in
  [`V8_FIRST_PRINT_PREREGISTRATION.md`](V8_FIRST_PRINT_PREREGISTRATION.md),
  before its first trade, as oxmgr app 51 in
  `output/paper/stream_migrate_v8_firstprint05_20261206`. One change from v6:
  `--min-first-print-sol 0.5` abandons the mint instead of quoting it when the
  first qualifying BUY print is dust. On the 10 development days the ≤−60 %
  crash rate fell 1.83 % → 1.25 % and PF rose 1.36 → 1.60, at 0.90 SOL lower
  PnL; the gate was selected on those same days, so the forward lane is the only
  clean test. Trades now record `entry_notional_sol` so the gate is auditable.
  300-trade checkpoint is behavioural; the edge read needs ~1,184 trades.
* **2026-12-06 18:35 UTC — v8 first 4.5 h live** (app 51): **9 closed, 0 open,
  +0.0842 SOL, 9/9 wins**, returns +8.2 % to +20.2 %, all 9 rows carry
  `entry_notional_sol` and the minimum is exactly 0.50 (gate audited, not just
  configured). `skips["first_print_too_small"] = 20` of 29 first prints (~69 %),
  and **no live first print reached 5 SOL** (max accepted 2.0), while the
  development set has **50 % of fast entries at >= 10 SOL**. That is not a feed
  bug: the first-print distribution has been shrinking for weeks (median ~80 SOL
  in early October, **0.50 SOL on 11-20…11-22**), so the absolute 0.5 cut sits at
  the *median* now and kept 75 % of the flow back then. In the recent regime the
  gate is well supported — 11-20…11-22, ≥0.5: PF **2.18**, crash **1.38 %** vs
  <0.5: PF 0.73, crash 3.45 % — but the threshold is regime-dependent by
  construction. Details and the checkpoint reading rules:
  [`V8_FIRST_PRINT_ADDENDUM.md`](V8_FIRST_PRINT_ADDENDUM.md). Nine trades say
  nothing about edge; the checkpoint is 300.
* **2026-12-08 10:10 UTC — v8 snapshot at 108 closed, then the host dropped.**
  **+0.6671 SOL, PF 4.68, win 88.0 %, median +10.0 %, p10 −2.7 %**, zero
  crashes, 108/108 horizon exits, all `pump-amm`. Per day: 12-06 +0.183 (25),
  12-07 +0.416 (67), 12-08 +0.069 (16). The exit quote is **−1.5 % median**
  against the feed mark (−10.8 % at p10), so marking exits at the Jupiter quote
  gives **+0.4919 SOL, PF 3.47, 86.1 % win, t = +4.98** — still strongly
  positive, so the result is not a feed-mark artifact. The entry quote is not
  usable as a mark (median −23.1 % vs the feed, a 17 ms post-open quote), so
  the conservative read is feed entry / quote exit. Two caveats stand: the
  distribution (88 % win, +10 % median) looks nothing like the pre-registered
  expectation (35.8 % win, +1.9 % median), so this is a favourable window
  until proven otherwise, and the checkpoint is still 300. Same-day control:
  v6 on 12-06 was 63 trades, 57 % win, −0.28 SOL; v8 on 12-06 was 25 trades,
  96 % win, +0.18 SOL. The host stopped answering ssh after this snapshot;
  `trades.jsonl` and `quotes.jsonl` are preserved at `/mnt/HDD/copy_work/v8/`.
* **2026-12-08 11:03 UTC — host reachable again, lane never restarted.** It had
  been up 2 d 10 h with 0 restarts; the outage was the operator's network path
  (a dead `tun0` plus sshd stalling at key exchange), not the VPS. The reading
  is unchanged at **108 closed, +0.6671 SOL**, and `filters.jsonl` kept growing
  throughout, so there is **no data gap**. No entries in the two hours after
  09:05 is ordinary for the gate: in that window the sample had ~6 pump-amm
  candidates, 2 killed by `entry_quote_impact` and 2 by
  `first_print_too_small`. The run directory is now backed up locally with
  `deploy/vps.sh pull`; see `docs/VPS_MIGRATION.md` for moving hosts.
* **2026-12-08 14:15 UTC — 112 closed, +0.6912 SOL, and the decision docs.**
  Written with 112 of 300: `docs/V8_CHECKPOINT_300.md` maps the frozen
  checkpoint to actions (no new thresholds; the in-sample `≥ 1.0` gate sweep is
  explicitly refused), and `docs/V8_LIVE_CANARY_PREREGISTRATION.md` fixes a
  30-trade live canary at **0.1 SOL / `max_open 1` / 0.15 SOL daily cap**, in
  its own app and run directory, never pooled with the paper sample.
  `src/v8_regime_monitor.py` prints the daily regime line (median gross vs
  break-even, gate rejection share, crash rate, exit-quote gap) and fires the
  pre-registered falsification tripwires; it is read-only and safe against a
  live lane. It is not wired into the lane, so the running sample is untouched.
* **2026-12-09 02:36 UTC — 153 closed, +1.1530 SOL, PF 5.09.** The lane is
  still paper and still on the same run directory and app; 0 crashes, 0 open.
  Win rate 88.2 %, median +10.1 %, t = +7.21, gate rejection **at most 51 %**
  on this sample (the exact rate was not persisted; see the 12-09 audit entry
  below), break-even 2.82 % at 0.1 SOL. Hits keep arriving at ~2.2/hour,
  so the 300-trade checkpoint is still ~2 days out. The sample now has
  **153 trades, not the 108/117 in the earlier notes**; do not pool those
  snapshots with it — they are strict prefixes of the same run.
  `deploy/vps.sh pull --no-secrets --no-code` refreshes the local backup.
* **2026-12-09 — infrastructure audit, strategy unchanged.** A source review of
  `3416674` found six issues; all were fixed without touching the v8 entry,
  horizon, fee, size or gates. (1) `state.json` now carries a strategy
  fingerprint and `load_state` refuses a resume whose strategy differs; a
  legacy file without the block still loads but logs the unverified keys.
  (2) Paper mode now takes `lane.lock`, like live. (3) `first_print_accepted`
  is counted at the gate and persisted; `v8_regime_monitor` uses it, so the
  rejection rate is no longer diluted by Jupiter entry drops — the frozen
  sample predates the counter and only supports "at most 51.3 %". (4) A
  missing or malformed `price_impact_pct` now fails closed as
  `entry_quote_impact_missing`. (5) An ambiguous live broadcast is rebuilt
  from the confirmed transaction's SOL/token balance deltas, not the prepared
  quote; if the deltas cannot be read the state stays `confirmed_unverified`
  and entries are blocked. (6) `--preset canary-v8` and
  `deploy/canary_v8.sh` pin the preregistered canary limits. The v8 paper
  sample is unchanged and remains unpooled.
* **2026-12-09 — second audit pass, strategy still unchanged.** A review of
  `940ca7d` found five gaps in the fixes above; all are closed in code only.
  (1) The fingerprint now includes `url`, `quote_slippage_bps`,
  `quote_max_slippage_bps` and `quote_timeout_s`, and live runs additionally
  pin the execution envelope (notional, reserve, daily loss, slippage, priority
  fee, Jito tip, close retry/stop, drift, reconcile interval). (2) A missing or
  unreadable `state.json` is now refused whenever the directory already holds
  trades, live intents or filter rows; a pre-fingerprint state needs
  `--allow-legacy-state` after review. (3) `write_summary` persists `state.json`
  on every tick, so the gate counters survive a flat restart, and they are also
  recovered from `summary.json` and `quotes.jsonl`. (4) Recovered fills strip
  the cluster fee, the configured Jito tip and token-account rent before
  booking trade value, and `_attach_fee` books fee + tip once. (5) The canary
  preset pins the safety envelope and refuses to start without an explicit
  priority fee and tip; the launcher no longer forwards arbitrary flags.
  Live trading remains disabled.
* **2026-12-09 — third audit pass, execution accounting only.** A review of
  `a6b717b` found three live-path gaps; all are closed without touching the v8
  entry, horizon, fee, size or gates. (1) A successful execute response that
  omits either executed amount no longer falls back to the prepared quote: it
  raises `live_missing_executed_amounts`, the lane rebuilds the fill from the
  confirmed transaction's balance deltas, and an unreadable transaction stays
  `confirmed_unverified` with entries blocked. The booked amounts are the
  wallet totals (`totalInputAmount` / `totalOutputAmount`), not the route
  results (`inputAmountResult` / `outputAmountResult`); both stay in raw.
  (2) Rent is now the actual lamport movement of the token accounts that
  appeared or closed in the transaction, not a fixed estimate. It is kept out
  of trade PnL but carried in the wallet ledger and in the in-memory balance,
  so a newly created ATA does not look like a trading loss and a closed one
  refunds correctly. (3) The entry preflight is
  `notional + reserve + priority fee + tip + network fee + rent`, and
  `--live-max-fee-sol` (canary: 0.0025 SOL, 2.5 % of notional) refuses a fee
  policy that could eat the reserve. The live fingerprint also includes the
  signer public key, mint allowlist, Jupiter base URL, HTTP timeout and retry
  count, and `starting_sol` joined the paper fingerprint. The canary preset now
  pins the complete `STRATEGY_KEYS` set, including `url`, `tick_ms` and the
  quote settings, and a test fails if a fingerprint field is added without a
  pinned canary value. Summary-only runs that observed candidates or counted
  gate/skip activity are treated as history when `state.json` disappears.
  Live trading remains disabled.
* **2026-12-11 — fourth audit pass, live race and shutdown hardening.**
  Strategy and fingerprints are unchanged. (1) A `PendingEntry` is marked
  in flight while its order is signed/broadcast/reconciled, so the 250 ms
  tick loop can no longer expire it mid-execution; `_open_live` also books a
  confirmed fill idempotently on its signature if the pending disappeared, so
  a landed buy cannot become an untracked position. (2) The broadcast
  signature is now captured per execution instead of a shared instance slot,
  so overlapping entry and exit orders reconcile their own transaction. (3)
  `summary.json` is written through a temp file and `os.replace`, and the
  regime monitor treats an unreadable summary as absent instead of crashing.
  (4) Shutdown drains in-flight live close tasks before closing the executor
  and HTTP client. (5) HTTP 5xx/408/429 after a broadcast is ambiguous and is
  reconciled; only 4xx is a definitive rejection. (6) CLI ranges are validated
  (`--horizon-s`, `--tick-ms`, `--entry-window-ms`, `--max-open`, `--fee`,
  `--min-notional-sol`, `--min-first-print-sol`, `--min-liquidity-sol`).
  (7) A recovered fill is journaled with its real value, fee and rent, so a
  crash-resume closes the position with the executed fee instead of 0. (8)
  The quote in-flight slot is released even when the quote task raises, and
  the periodic balance/wallet refreshes are tracked and cancelled on shutdown.
  (9) The canonical oxfile command no longer passes `--allow-legacy-state`
  permanently; a pre-fingerprint sample is audited once with the flag.
  (10) Effective live fees are resolved once from the executor config, so
  environment-supplied priority fees and Jito tips drive the fingerprint,
  the balance preflight and the fee-budget check instead of the raw CLI
  defaults. The RPC endpoint is fingerprinted as a SHA-256 digest (never the
  secret URL itself), so a changed endpoint refuses a resume. (11)
  `deploy/run_lane.sh` only auto-migrates the exact canonical v8 sample; any
  other legacy directory needs an explicit `ALLOW_LEGACY_STATE=1` opt-in.
  Live trading remains disabled.
* **2026-12-11 — v9 stop screen (research only) and mark capture.** Added
  `src/v9_stop_study.py`, an archive replay of the frozen v8 entry contract
  with a one-parameter stop, plus `--mark-log`, which records every closed
  position's intrabar min/max mark in `marks.jsonl`. The flag is observation
  only, off by default, and deliberately absent from `STRATEGY_KEYS`, so it
  cannot change a fingerprint. The screen **rejected** the stop: the local
  10 h window made +0.2321 SOL without a stop and +0.0906…+0.1487 with one;
  the VPS 10 h window was −0.0117 SOL without and within ±0.03 with, with the
  "best" level moving between windows. No strategy parameter changed, v8 is
  still running, and `docs/V9_PREREGISTRATION.md` records the screen, the
  disclosure (in-sample, signal-only) and the bar for a future variant.
* **2026-12-11 14:20 UTC — v8 forward sample stopped early at 37 closes.** The
  canonical paper lane was stopped by decision, not by a gate failure, and the
  oxmgr app was deleted so a daemon restart cannot resurrect it (the definition
  stays in `oxfile.toml`). Final state: 37 closed, 0 open, −0.0561 SOL, PF 0.80,
  win 70.3 %, entries 01:43–14:18 UTC. The 300-close checkpoint was not
  reached, so the sample gets **no verdict** and stays unpooled; the run
  directory keeps `NOTE.md`. The decision rested on the negative forward
  sample, the two disjoint 10-hour replays (positive local, flat-to-negative
  VPS; negative at 50 bps/side and at live cost), the rejected stop screen in
  `docs/V9_PREREGISTRATION.md`, and the ~1.985 %/side live cost against a
  ~2.8 %/trade in-sample edge. Live trading remains disabled. The redesign
  fork is recorded in `docs/NEXT_STAGE.md`.
* **2026-12-11 — execution-cost spike on the stopped v8 sample.** Added
  `src/execution_cost_spike.py`, a reserve-based cost measurement over a run
  directory. On the 37-trade forward sample the explicit pool + platform +
  price-impact cost of a 0.1 SOL round trip is **0.547 %/side (1.094 % round
  trip)**, not the 1.25 %/side paper overlay or the 1.985 %/side development
  sensitivity. Fixed priority+tip+signature is 0.034 % round trip; ATA rent is
  2.039 % per position and is **not** reclaimed by the executor, so all-in is
  1.584 %/side unless the account is closed. The forward gross edge is
  0.98 %/trade (break-even 0.49 %/side), so at measured explicit cost the
  sample is **−0.0060 SOL** with rent reclaimed and −0.0815 SOL with it locked.
  Quotes were explicitly excluded from the cost input: the entry quote sits
  23.9 % below the feed print (p10 −46.8 %) and quote-marked PnL is +1.2449 SOL
  against −0.0561 recorded, so they are stale routes, not fills. No strategy
  parameter changed, live trading remains disabled, and the record is
  `docs/EXECUTION_COST_SPIKE.md`.
* **2026-12-11 — ATA rent reclaim (dry-run by default).** The cost spike showed
  the executor leaves each token account open, locking 0.00203928 SOL
  (2.039 % of a 0.1 SOL ticket) per mint. Added `src/rent_reclaim.py` (derives
  the ATA, builds the SPL `CloseAccount` instruction 9, signs it) and
  `src/reclaim_ata_rent.py` (reads a run's mints, plans the sweep, and only
  with `--execute` plus `SOLANA_PRIVATE_KEY`/`SOLANA_RPC_URL` sends one close
  per empty account). Also added `LiveSolanaExecutor.close_token_account()`;
  the lane does not call it, so live behaviour is unchanged. On the 37-trade
  v8 sample the dry run plans **37 accounts / 0.0755 SOL** of rent. Nothing was
  signed; `CloseAccount` refuses a non-zero balance, so a sweep cannot move
  tokens. Live trading remains disabled.
* **2026-12-11 — ATA rent recover hardened (auto-close flag, confirmation, real
  refund).** Added `LiveSolanaExecutor.close_account_and_confirm()`: it checks
  the token balance, refuses a non-empty account, sends `CloseAccount`, polls
  for confirmation, and reads the actual fee, gross refund and net wallet
  movement from the confirmed transaction. `src/reclaim_ata_rent.py` now uses
  that path, journals one row per attempt (`--journal PATH`), and remains a dry
  run by default. The lane can reclaim after a full exit via
  `--live-reclaim-ata-rent`, **off by default** and pinned off in `CANARY_V8`;
  a partial exit is never closed and a reclaim failure is journaled without
  touching the trade. The refund (minus fee) is credited to the live balance
  ledger so the drift check stays accurate. On the 37-trade v8 sample the dry
  run still plans 37 accounts / 0.0755 SOL. Nothing was signed; live trading
  remains disabled.
* **2026-12-11 — route measurement in the paper lane (direct pump-amm reference
  beside the aggregator quote).** The cost spike could not say whether the
  aggregator route (dflow/okx/metis) beats the direct pool, because it only had
  the aggregator quote. The lane now keeps the latest supported WSOL pool
  snapshot per live candidate from events it already parses (no extra request,
  bounded, dropped on close) and writes a `direct` block plus a `route` block
  into every entry, roundtrip and exit row in `quotes.jsonl`. The direct quote
  is computed by `execution_simulator.direct_buy_quote` / `direct_sell_quote`,
  the same constant-product math as `ExecutionSimulator.execute`, and pinned to
  it by tests. `route.aggregator_edge_pct` is positive when the aggregator beats
  the pool; the `direct` block carries `age_ms` so a routing advantage can be
  told apart from a stale-reserve artifact. The value is measurement only: it is
  never read by the entry guard or the close logic, no strategy key changed and
  no PnL moved. `src/execution_cost_spike.py` aggregates it into a `routes`
  block and prints it in the report. Live trading remains disabled.
* **2026-12-13 — v8-directentry started (0.2 SOL, impact fallback, rent
  reclaim).** Pre-registered in
  [`DIRECTENTRY_PREREGISTRATION.md`](DIRECTENTRY_PREREGISTRATION.md) before the
  first trade, as `output/paper/stream_migrate_v8_directentry_20261213`, never
  pooled with the frozen 0.1 SOL sample. Three bundled changes: keep a candidate
  whose aggregator buy route reports an unusable `priceImpact` but whose direct
  pump-amm quote is inside the ceiling (`entry_impact_fallback`), reclaim ATA
  rent in the live path (paper no-op), and double the stake to 0.2 SOL. The
  gate, 150 ms deadline, 30 s horizon, `max_open 10` and exit are unchanged.
  Two interim reads at 187 closed are in the pre-registration: the fallback
  cohort looked like the volatile half, but the sharper cut is whether the
  first buy quote was ready, and the two are confounded.
* **2026-12-14 23:31 UTC — v8-directentry 300-trade checkpoint passed.** First
  300 closes: **+1.9688 SOL, PF 1.66, win 56.0 %, median +4.3 %, crash 1.67 %**,
  0 forced closes, gate audited 300/300 with min 0.50. No falsification rule
  fired and the deployment/promotion bar is met, so the lane continues — this is
  a keep/stop answer, not an edge verdict and not a live authorisation. Marking
  exits at the recorded Jupiter exit quote instead of the feed print gives
  **+1.1062 SOL, PF 1.34, 90 % CI [−0.00054, +0.00783]**: the exit mark is a
  median −1.54 % optimistic (≈44 % of the edge), which is the number the canary
  has to match. The raw fallback cohort is worse than guarded, but the
  pre-registration's correction is confirmed at 300 (80 of 82 retries are
  fallback; conditional on the first attempt the fallback half is **better**),
  so the fallback is **not** dropped on that comparison — the clean lever is
  the firstquote window, which is at 25/100 retries and therefore `not yet`.
  Full record: [`V8_DIRECTENTRY_CHECKPOINT_300.md`](V8_DIRECTENTRY_CHECKPOINT_300.md).
* **2026-12-16 02:31 UTC — firstquote window closed: `shelve`.** The 100th
  post-anchor retry landed at 02:31:40 UTC and froze the pre-registered window.
  Counterfactual retry cohort: **n=100, −0.4153 SOL, mean −0.00415, 90 % CI
  [−0.00953, +0.00253], PF 0.58, 22.0 % net winners**; first-attempt cohort to
  that instant: **n=236, +2.3177 SOL, mean +0.00982, PF 2.16, 69.1 %**. The
  point estimate clears the mean bar and the direction is as predicted, but the
  CI is not entirely below 0, so the pre-registered rule is **shelve**: the
  `--entry-quote-not-ready-retries 0` gate is **not adopted and not queued for
  live**, the parent keeps retries 8, no second sample exists and nothing is
  retuned. The window is frozen at the bar, not extended. Full record:
  [`FIRSTQUOTE_PREREGISTRATION.md`](FIRSTQUOTE_PREREGISTRATION.md) §7.
* **2026-12-16 — `v8-printcap` pre-registered (not active).** The 602-trade
  directentry sample shows the other end of the first-print distribution is the
  larger leak: a first qualifying print `< 10 SOL` made **+5.0802 SOL, PF 2.58,
  76.5 % net wins, max DD −0.373** (n=302) while `≥ 10 SOL` lost **−2.0265 SOL,
  PF 0.21, 25.0 % wins** (n=300, including 161 prints larger than the whole
  pool). The parent at 602 was +3.0537 SOL, PF 1.53, 50.8 % wins. The new
  variant adds one off-by-default flag, `--max-first-print-sol` (10 = abandon a
  mint whose first buy is a large sniper/bundle print), in a new run directory;
  the parent stays unchanged until activation. 125 of the 128 recorded retries
  live in this cohort, so the cap subsumes the firstquote filter. Full
  pre-registration: [`PRINTCAP_PREREGISTRATION.md`](PRINTCAP_PREREGISTRATION.md).
* **2026-12-16 — `v8-printcap10` activated.** The operator pointed the managed
  `stream-migrate` app at
  `output/paper/stream_migrate_v8_printcap10_20261216` and set
  `LANE_MAX_FIRST_PRINT_SOL=10` in the VPS `.env`. The parent
  `stream_migrate_v8_directentry_20261213` is frozen at its last trade and is
  never extended or pooled. Everything else is inherited: 0.2 SOL stake, 0.5
  SOL first-print floor, 150 ms deadline, 30 s horizon, `max_open 10`, quote
  guards/fallback and retries 8. Paper only; `LIVE_TRADING_ENABLED=0`.
* **2026-12-16 — `v8-printcap10` frozen; `v8-nocap` pre-registered.** The
  printcap sample stopped at **15 closed, +0.0071 SOL, PF 1.0312, 66.7 % wins,
  median +6.94 %**, 0 forced closes and 21 `first_print_too_large` skips; its
  `NOTE.md` records the freeze and it is never extended or pooled. The archive
  replay of the latest five available days (14:00–23:59 UTC,
  2026-11-18..22) did not support the cap: cap10 made **+1.3325 SOL over 172
  trades** while uncapped made **+6.8829 SOL over 310** after excluding
  implausible >10×-pool prints (better PF and tail). The most recent 10-hour
  window alone (2026-11-22) was cap10 −0.0866 SOL vs uncapped +0.1191 SOL.
  The replay contains huge notional artifacts, so the no-cap rule is re-tested
  forward rather than assumed correct. New pre-registration:
  [`NOCAP_PREREGISTRATION.md`](NOCAP_PREREGISTRATION.md); new run directory
  `output/paper/stream_migrate_v8_nocap_20261216`; one change against printcap10:
  `LANE_MAX_FIRST_PRINT_SOL=0`.
* **2026-12-16 — live failure normalization (no strategy change).** The live
  executor and lane now convert metadata, quote, HTTP/JSON, RPC, journal,
  configuration and task failures into stable `live_*` reasons or fail-closed
  skips; a pre-broadcast journal failure never broadcasts, an unexpected
  post-broadcast error is reconciled as ambiguous, and confirmed fills survive
  fee/journal lookup failures. Live tasks, tick-loop state writes and shutdown
  no longer leak exceptions; startup errors exit with a clean `SystemExit`.
  Verified with mocked execution only (**1,172 tests passed, 111 subtests**).
  No key was read and no transaction was signed or broadcast. See
  [`LIVE_READINESS.md`](LIVE_READINESS.md) §7.
* **2026-12-18 — `v8-nocap` 300-close checkpoint: failed on concentration,
  frozen at 303 closes.** First 300 closes: **+1.2632 SOL, PF 1.37, 54.0 %
  wins, `crash60` 1.67 %, 0 forced closes**. Top-5 PnL was **145.6 % of net**,
  the best trade alone **92.6 %**, and the remaining 299 trades made +0.0935
  SOL at PF 1.03. First print `< 10 SOL`: n=159, +2.2630 SOL, PF 2.13; `>= 10
  SOL`: n=141, −0.9998 SOL, PF 0.29. Hybrid quote PnL +1.0177 SOL, PF 1.30
  (−0.0275 SOL / PF 0.99 excluding the best trade). The lane was stopped with
  0 open / 0 pending; the directory is frozen and never extended or pooled.
  Full record: [`V8_NOCAP_CHECKPOINT_300.md`](V8_NOCAP_CHECKPOINT_300.md).
* **2026-12-18 — VPS synced to `ac35907`; `v8-printcap10` forward re-test
  pre-registered and activated.** The VPS repo was fast-forwarded from
  `3964cc7` to `ac35907` (after removing the two untracked duplicates that
  were byte-identical to tracked files), so the provenance/timestamp
  instrumentation is active for the new sample. New run directory
  `output/paper/stream_migrate_v8_printcap10_20261218` with
  `LANE_MAX_FIRST_PRINT_SOL=10`; the frozen directories are never extended or
  pooled. Pre-registration:
  [`V8_PRINTCAP10_FORWARD_20261218.md`](V8_PRINTCAP10_FORWARD_20261218.md).
  Paper only; `LIVE_TRADING_ENABLED=0`.
* **2026-12-19 — Swap API V2 review fixes (live/offline only).** No strategy
  parameter, guard, size or frozen sample quote schema changed.
  (1) Live fills book `totalInputAmount` / `totalOutputAmount` (wallet totals)
  and keep both those and `inputAmountResult` / `outputAmountResult` in raw;
  a missing wallet total still raises `live_missing_executed_amounts`.
  (2) `fee_probe.py` reads the live payload shape (`raw['prepared']` +
  `raw['execute']`), books wallet totals, and leaves missing executed amounts
  unmeasured instead of falling back to quotes or summing one leg.
  (3) A 200 `/execute` without `status` is rejected as ambiguous
  (`live_execute_result_failed`); live orders explicitly send
  `broadcastFeeType=exactFee` when a priority fee or Jito tip is configured.
  (4) `cost_audit.py` separates total `feeBps` from `platformFee.feeBps` and
  uses the total for quote-embedded cost. Quote-row fee/sponsorship persistence
  is deferred to a new sample so the active sample is untouched. Live trading
  remains disabled.
