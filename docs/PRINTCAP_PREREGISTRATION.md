# v8-printcap — abandon a mint whose first buy is a large sniper print

Status: **frozen 2026-12-16 at 15 closed trades.** The managed lane ran in
`output/paper/stream_migrate_v8_printcap10_20261216` with
`LANE_MAX_FIRST_PRINT_SOL=10`; the parent lane is frozen. Final sample:
**+0.007101 SOL, PF 1.0312, 66.7 % wins, median +6.94 %**, 0 forced closes,
21 `first_print_too_large` skips. The directory is never extended, pooled or
retuned. The replacement no-cap sample is
[`NOCAP_PREREGISTRATION.md`](NOCAP_PREREGISTRATION.md), pre-registered before
its first trade. Paper only; `LIVE_TRADING_ENABLED=0`. This was a new variant in a
new run directory, never a retune of `stream_migrate_v8_directentry_20261213`
and never pooled with it or with any earlier sample.

It changes **one** rule against directentry: abandon a mint when its first
qualifying BUY print is **at least 10 SOL** (`--max-first-print-sol 10`). The
first-print floor (0.5 SOL), the 150 ms entry deadline, the 30 s exit, the
quote guards and fallback, the 0.2 SOL stake, `max_open 10`, the 1.25 %/side fee
and the retry budget are inherited unchanged.

## 1. Why

The `< 0.5 SOL` floor was added because a dust first buy is usually a seller
exiting into the migrate. The same decomposition on the full 602-trade
directentry sample shows the **other end** of the print distribution is the
bigger leak: a first print ≥ 10 SOL is a sniper/bundle buying the whole launch,
and the lane enters after the pump.

| first qualifying print | n | PnL SOL | mean/trade | net win | PF | max DD |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `< 10 SOL` | 302 | **+5.0802** | **+0.01682** | **76.5 %** | **2.58** | **−0.373** |
| `≥ 10 SOL` | 300 | **−2.0265** | −0.00676 | 25.0 % | 0.21 | −0.881 |

Same sample, parent total: **+3.0537 SOL, PF 1.53, 50.8 % net wins, max DD
−0.790**. Removing the `≥ 10 SOL` cohort adds +2.03 SOL of losses back, halves
the drawdown and lifts net wins from 50.8 % to 76.5 %.

The split holds on every day of the sample, not just in aggregate — including
the most recent regime, when the first-print median shifted to 13 SOL:

| day | kept `< 10` n | PnL | win | PF | skipped `≥ 10` PnL |
| --- | ---: | ---: | ---: | ---: | ---: |
| 12-13 | 58 | +1.7013 | 81.0 % | 3.57 | −0.079 |
| 12-14 | 116 | +1.1560 | 76.7 % | 1.87 | −0.733 |
| 12-15 | 97 | +1.6294 | 77.3 % | 3.08 | −0.549 |
| 12-16 | 31 | +0.5935 | 64.5 % | 2.33 | −0.666 |

Four positive days out of four, including the most recent regime.

## 2. What the `≥ 10 SOL` cohort actually is

Not one population but two, both bad:

* **Large fixed-size snares** — the first print lands on round bot sizes
  (11.0 SOL ×53, 13.0 ×42, 12.0 ×16, 15.0 ×19). The mint has already been
  bought through by a sniper; the lane's 0.2 SOL entry buys the top. These
  mints are normal pump-amm tokens (implied supply ≈ 1e9, pool ≈ 67 SOL).
* **Off-scale prints** — the first print notional exceeds the whole pool
  liquidity (161 trades, PnL −0.895, 11.8 % net wins). On these the implied
  supply is ~2e7 instead of ~1e9 and the print range is 40 → 25 000 SOL. The
  direct pump-amm reserve spot agrees with the feed price, so it is not a
  display glitch; they are a different launch population that is flat at 30 s
  and loses the fee.

The cap at 10 SOL covers both. The `5–10 SOL` bucket (n = 21, +1.762 SOL,
95.2 % net wins) stays in; it is small and not worth a second threshold.

The retry cohort is almost entirely inside this leak: 125 of the 128 recorded
retries are `≥ 10 SOL`. On the kept cohort only 3 retries occurred (all
winners). So `v8-printcap` does not stack with `v8-firstquote`; it subsumes it.

## 3. The rule

`--max-first-print-sol 10.0` (default `0` = off, so the parent and the live
canary are unchanged). When the first qualifying BUY print for a mint has
canonical notional `>= max_first_print_sol`, the mint is abandoned exactly like
the dust gate: the pending entry is dropped and the lane never quotes it.
Later prints cannot revive an abandoned mint. The skip counter is
`first_print_too_large`.

The field is part of the strategy fingerprint: a resume with a different cap is
refused, and a variant run cannot mix with the parent.

## 4. Assessment (in-sample)

Decision rule to adopt the variant for forward running, measured on the
directentry sample at 602 closes (same sample that selected the threshold, so
this is a **selection**, not a verdict):

| test | result | pass |
| --- | ---: | --- |
| kept PnL > 0 | +5.08 SOL | yes |
| kept PF ≥ 1.20 | 2.58 | yes |
| kept `crash60` ≤ 2.5 % | 1.7 % | yes |
| kept max DD ≤ parent max DD | −0.373 vs −0.790 | yes |
| kept top-5 concentration ≤ parent | 26.9 % vs 44.8 % | yes |
| positive every day of the sample | 4 / 4 | yes |

## 5. Forward contract (once activated)

* New run directory:
  `output/paper/stream_migrate_v8_printcap10_20261216`.
* The parent `stream_migrate_v8_directentry_20261213` is **frozen at its last
  trade** and never extended, pooled or retuned.
* Same rule family, same 0.2 SOL stake, same fee, same guards and retries; only
  the print cap differs.
* **Kill criteria** (checked at every 100 closes): stop and write `NOTE.md` if
  PnL < 0 and `crash60` > 2.5 %.
* **300-close checkpoint** (pre-registered, pass/fail):
  * PnL > 0, PF ≥ 1.20, `crash60` ≤ 2.5 %;
  * top-5 PnL concentration no worse than the parent's 44.8 %;
  * executable read (shadow quote PnL) reported next to the mark read;
  * report the first-print mix: the kept `< 10 SOL` share and the rejected
    `≥ 10 SOL` rate, so a regime that stops producing large prints is visible.
* The 300-checkpoint does **not** authorise live trading. Live remains gated by
  `docs/LIVE_READINESS.md`, `docs/V8_LIVE_CANARY_PREREGISTRATION.md` and the
  key custody list.

## 6. Not changed

Entry deadline, horizon, quote guards, fallback, impact source, slippage,
retries, stake, fee, `max_open`, Telegram, `LIVE_TRADING_ENABLED=0`. No change
to the parent lane's running command or `.env`.

## 7. Activation and freeze

Activation was a separate, explicit operator action: point `oxfile.toml` at the
new run directory, set `LANE_MAX_FIRST_PRINT_SOL=10` in `.env`, and restart
`stream-migrate`. **Activated 2026-12-16**; the VPS `.env` carried
`LANE_MAX_FIRST_PRINT_SOL=10`, `oxfile.toml` pointed at the new run directory,
and the parent sample was frozen at its last trade.

**Frozen 2026-12-16 at 15 closed trades** after the archive replay did not
support the cap. See the run-directory `NOTE.md` and
[`NOCAP_PREREGISTRATION.md`](NOCAP_PREREGISTRATION.md). This directory is never
extended, pooled or retuned; the flag is `0` for the replacement sample.

`--preset canary-v8` pins `max_first_print_sol: 0.0`; a live variant would need
its own pre-registration and amendment before any fill.
