# v8-nocap — revert the first-print cap

Status: **pre-registered 2026-12-16, before the first trade.** Paper only;
`LIVE_TRADING_ENABLED=0`. This is a new, separate sample in a new run
directory, never a retune of `stream_migrate_v8_printcap10_20261216` and never
pooled with it, the frozen `stream_migrate_v8_directentry_20261213` or any
earlier sample.

It changes **one** rule against `v8-printcap10`: the first-print cap is off
(`--max-first-print-sol 0`). Everything else is inherited unchanged: 0.2 SOL
stake, 0.5 SOL first-print floor, 150 ms entry deadline, 30 s horizon,
`pump-amm` only, quote guards and fallback, retries 8 and `max_open 10`.

## 1. Why this variant

`v8-printcap10` was pre-registered from the 602-trade directentry sample,
where first prints `>= 10 SOL` lost −2.0265 SOL at PF 0.21 while the
`< 10 SOL` cohort made +5.0802 SOL. That live sample was frozen on 2026-12-16
at **15 closed, +0.0071 SOL, PF 1.0312**, with 21 `first_print_too_large`
skips. Its `NOTE.md` records the freeze; it is never extended.

The archive replay does **not** reproduce the cap's advantage. On the latest
five available archive days, 14:00–23:59 UTC each:

| policy | n | PnL SOL | PF | win | median | p10 | `tail40` |
|---|---:|---:|---:|---:|---:|---:|---:|
| print cap 10 | 172 | **+1.3325** | 1.44 | 55.8 % | +5.20 % | −35.7 % | 9.3 % |
| no cap, all rows | 365 | **+12.7348** | 4.13 | 46.3 % | +2.11 % | −10.4 % | 4.4 % |
| no cap, exclude >10× pool notional | 310 | **+6.8829** | 2.80 | 52.6 % | +3.07 % | −13.8 % | 5.2 % |
| no cap, exclude >1× pool notional | 207 | **+2.2031** | 1.70 | 58.5 % | +5.85 % | −20.7 % | 7.7 % |

The most recent 10-hour window alone (2026-11-22 14:00–23:59 UTC) was
cap10 **−0.0866 SOL** over 30 trades versus uncapped **+0.1191 SOL** over 56.

The replay is not a clean referee: it contains physically implausible huge
first prints (for example 4,257 and 4,758 "SOL" in a 67 SOL pool), mostly on
`token-2022` tokens. The table therefore also reports the uncapped result after
excluding prints larger than 10× and 1× pool liquidity. The cap still does not
show an advantage in those filtered reads. The live parent's large-print
cohort was negative; the archive's is positive. The two sources disagree, so
the no-cap rule is being re-tested forward rather than assumed correct.

## 2. Frozen rule

| item | value |
|---|---|
| signal | `action == "migrate"`, `quoteMint == WSOL` |
| gate | `quoteInPool >= 30 SOL` |
| venue | `pool == "pump-amm"` |
| entry | first qualifying `buy` print within **150 ms**; floor **0.5 SOL**; no upper cap |
| quote | Jupiter entry quote required; guards: impact ceiling 25 %, price gap 3×, fallback on |
| exit | last print at/before **entry + 30 s**, freshness 60 s |
| size | 0.2 SOL paper notional, `max_open 10` |
| costs | 1.25 %/side |
| retries | `entry_quote_not_ready_retries = 8` |
| run directory | `output/paper/stream_migrate_v8_nocap_20261216` |

Live trading remains disabled. The paper mark is the feed print, not a live
fill; the executable read is reported separately and is not a promotion rule.

## 3. Checkpoints

A kill review is read at every 100 closes:

* stop and write `NOTE.md` if PnL < 0 **and** `crash60` > 2.5 %.

The 300-close checkpoint is pass/fail:

* PnL > 0;
* PF >= 1.20;
* `crash60` <= 2.5 %;
* top-5 PnL concentration no worse than the frozen printcap10/directentry
  reference;
* report the first-print mix, including the share of entries `>= 10 SOL`, so a
  regime that stops producing large prints is visible.

The 300 checkpoint does **not** authorise live trading. Live remains gated by
[`LIVE_READINESS.md`](LIVE_READINESS.md),
[`V8_LIVE_CANARY_PREREGISTRATION.md`](V8_LIVE_CANARY_PREREGISTRATION.md) and
[`KEY_CUSTODY.md`](KEY_CUSTODY.md).

## 4. Not changed

Entry deadline, horizon, quote guards, fallback, impact source, slippage,
retries, stake, fee, `max_open`, Telegram and `LIVE_TRADING_ENABLED=0`. The
frozen `stream_migrate_v8_printcap10_20261216` directory is never extended.

## 5. Activation

The operator sets `LANE_MAX_FIRST_PRINT_SOL=0` in `.env`, points
`oxfile.toml` at the new run directory and restarts `stream-migrate`. The flag
stays `0` for this run; changing it starts a different experiment.