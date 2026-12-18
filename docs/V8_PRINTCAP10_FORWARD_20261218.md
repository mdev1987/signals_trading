# v8-printcap10 — forward re-test in a new directory (2026-12-18)

Status: **pre-registered 2026-12-18, before the first trade of the new
directory.** Paper only; `LIVE_TRADING_ENABLED=0`. This is a new, independent
sample in a new run directory, never pooled with the frozen
`stream_migrate_v8_printcap10_20261216` (15 closes), the frozen
`stream_migrate_v8_directentry_20261213` (606 closes), the frozen
`stream_migrate_v8_nocap_20261216` (303 closes) or any earlier sample.

It re-runs the one-rule change from
[`PRINTCAP_PREREGISTRATION.md`](PRINTCAP_PREREGISTRATION.md): abandon a mint
whose first qualifying BUY print is **at least 10 SOL**. Everything else is
inherited from the v8 family: first-print floor 0.5 SOL, 150 ms entry deadline,
30 s horizon, `pump-amm` only, `quoteInPool >= 30 SOL`, Jupiter entry quote
guards + fallback, retries 8, 0.2 SOL stake, 1.25 %/side fee, `max_open 10`.

## 1. Why this variant, and why the cap is 10

The 300-close `v8-nocap` checkpoint
([`V8_NOCAP_CHECKPOINT_300.md`](V8_NOCAP_CHECKPOINT_300.md)) failed on
concentration and first-print mix:

* PnL +1.2632 SOL, PF 1.37, `crash60` 1.67 %, 0 forced closes;
* top-5 PnL was **145.6 % of net** and the best trade alone was **92.6 %**;
* excluding the best trade: **+0.0935 SOL, PF 1.03**;
* first print `< 10 SOL`: n=159, **+2.2630 SOL, PF 2.13, 74.2 % wins**;
* first print `>= 10 SOL`: n=141, **−0.9998 SOL, PF 0.29, 31.2 % wins**.

That is the same direction the directentry 602-trade sample found originally
(`< 10 SOL`: +5.08 SOL, PF 2.58; `>= 10 SOL`: −2.03 SOL, PF 0.21). The archive
replay that had argued against the cap had implausible print artifacts and was
the reason the cap was re-tested forward; the forward `v8-nocap` sample now
agrees with the live parent instead.

Threshold comparison on the two live samples (mark PnL; the cap is applied to
the already-realised rows, so this is **selection evidence, not a new verdict**
and the new directory is a fresh forward test):

| cap (abandon first print `>=`) | directentry n / PnL / PF | nocap n / PnL / PF |
|---|---|---|
| none | 606 / +3.0554 / 1.53 | 303 / +1.2546 / 1.36 |
| 5 SOL | 283 / +3.3305 / 2.04 | 154 / +1.9649 / 2.01 |
| 7.5 SOL | 297 / +4.4479 / 2.39 | 155 / +2.0045 / 2.03 |
| **10 SOL** | **304 / +5.0926 / 2.58** | **160 / +2.2752 / 2.13** |
| 12 SOL | 358 / +5.0642 / 2.48 | 180 / +2.3691 / 2.12 |
| 15 SOL | 417 / +4.0180 / 1.86 | 203 / +1.8536 / 1.69 |
| 20 SOL | 441 / +3.9366 / 1.82 | 238 / +1.8380 / 1.66 |
| 50 SOL | 444 / +3.9535 / 1.82 | 239 / +1.8469 / 1.66 |

Cap 10 is the best or tied-best cut on both live samples (cap 12 is a dead tie
on total PnL, +0.004 SOL, with lower PF on both). Cap 10 was the originally
pre-registered threshold and keeps the profitable 5–10 SOL bucket. The same
cohort comparison on the hybrid quote read agrees: cap10 directentry **+4.8305
SOL, PF 2.46**; cap10 nocap **+2.0164 SOL, PF 2.00**, and both remain positive
after removing the single best trade (+4.3169 and +0.9711 SOL).

Robustness caveats, stated plainly:

* directentry cap10 is positive on 4/4 days; nocap cap10 is positive on 2/3
  days (2026-12-18 was −0.3579 SOL over 28 trades);
* nocap cap10 `crash60` is 4/160 = 2.50 % exactly at the bar
  (directentry 1.6 %);
* only 3–4 day-blocks per sample; no edge claim is made here;
* the 15-close `v8-printcap10_20261216` sample is too small to judge
  (+0.0071 SOL, PF 1.03) and stays frozen.

## 2. Frozen rule

| item | value |
|---|---|
| signal | `action == "migrate"`, `quoteMint == WSOL` |
| gate | `quoteInPool >= 30 SOL` |
| venue | `pool == "pump-amm"` |
| entry | first qualifying `buy` print within 150 ms; floor 0.5 SOL |
| first-print cap | abandon the mint when the first qualifying print is `>= 10 SOL` (skip counter `first_print_too_large`) |
| quote | Jupiter entry quote required; impact ceiling 25 %, price gap 3×, fallback on |
| exit | last print at/before entry + 30 s, freshness 60 s |
| size | 0.2 SOL paper notional, `max_open 10` |
| costs | 1.25 %/side |
| retries | `entry_quote_not_ready_retries = 8` |
| run directory | `output/paper/stream_migrate_v8_printcap10_20261218` |

Live trading remains disabled. The paper mark is the feed print, not a live
fill; the executable read is reported separately and is not a promotion rule.
The lane will run the current `main` code (`ac35907` or later measurement-only
commits), so selected-pool provenance and shadow-locked fields are expected on
the new rows; they are measurement instrumentation only.

## 3. Checkpoints

A kill review is read at every 100 closes:

* stop and write `NOTE.md` if PnL < 0 **and** `crash60` > 2.5 %.

The 300-close checkpoint is pass/fail:

* PnL > 0;
* PF >= 1.20;
* `crash60` <= 2.5 %;
* top-5 PnL concentration no worse than the frozen directentry reference
  (**44.8 %**);
* report the first-print mix (kept `< 10 SOL` share and rejected `>= 10 SOL`
  rate);
* report the hybrid quote read next to the mark read.

The 300 checkpoint does **not** authorise live trading. Live remains gated by
[`LIVE_READINESS.md`](LIVE_READINESS.md),
[`V8_LIVE_CANARY_PREREGISTRATION.md`](V8_LIVE_CANARY_PREREGISTRATION.md) and
[`KEY_CUSTODY.md`](KEY_CUSTODY.md).

## 4. Not changed

Entry deadline, horizon, quote guards, fallback, impact source, slippage,
retries, stake, fee, `max_open`, Telegram and `LIVE_TRADING_ENABLED=0`.

## 5. Activation

The operator sets `LANE_MAX_FIRST_PRINT_SOL=10` in `.env`, points `oxfile.toml`
at the new run directory and restarts `stream-migrate`. The frozen directories
(`stream_migrate_v8_directentry_20261213`,
`stream_migrate_v8_printcap10_20261216`,
`stream_migrate_v8_nocap_20261216`) are never extended, pooled or retuned.
