# v8-printcap10 live canary (canary02) — pre-registration

Status: **pre-registered 2026-12-23, before the first trade of the new run
directory. Not armed, not started, and not approved for launch.** This is a
new live rule set and a new run directory; it does **not** amend or re-tune the
frozen [`V8_LIVE_CANARY_PREREGISTRATION.md`](V8_LIVE_CANARY_PREREGISTRATION.md)
(`canary-v8`, run directory
`output/live/stream_migrate_v8_printcap10_canary01`). The original canary
remains frozen with its closed trades and was stopped by the operator; never
pool, extend or edit it.

This canary tests the **live execution path** of the v8-printcap10 forward
contract with the small live tail controls described below. It is not an edge
claim and is never pooled with paper v8-printcap10 (`stream_migrate_v8_printcap10_20261218`),
v8-nocap, v8-directentry, the v4 canary, the archive study or any other sample.

## 1. Why a new pre-registration

The frozen `canary-v8` canary closed four live trades and all four were losses:

- total realised PnL: **−0.051264392 SOL** (0/4 wins, profit factor 0.0);
- worst closed trade: `5MzT9LfgDsWGGVcvoZi12GbwvDyggh2hG1zbnDVwpump`, exit
  PnL **−0.032306181 SOL** (a return around **−32.3%** at the 0.1 SOL stake);
- final chain / persisted wallet balance: **0.334302509 SOL**;
- the worst trade exited with an empty Token-2022 ATA whose rent was not
  reclaimed because the frozen `canary-v8` preset pins
  `live_reclaim_ata_rent=False`.

Those trades are live-sample evidence about the execution path: the paper
marks and the live fills diverged enough that the canary stopped losing before
any positive close. Changing any live rule after those fills requires a new
pre-registration and a new run directory. This document is that new
pre-registration.

The four changes below are deliberately split by purpose:

1. restore the v8-printcap10 **10 SOL first-print cap** (already frozen in the
   paper forward contract and its pre-registration);
2. turn on **ATA rent reclaim after a full exit** (the first canary left the
   last Token-2022 ATA rent sitting in the closed account);
3. add a live-only **−40% latched stop-loss** on a fresh feed mark;
4. add a live-only **+50% entry-quote premium cap** before the existing 3×
   price-gap guard.

The two live risk controls are **tail-risk controls, not proven edge**.
Research explicitly rejected hard stops as edge-improving:
[`V9_PREREGISTRATION.md`](V9_PREREGISTRATION.md) and
[`EXIT_POLICY_STUDY.md`](EXIT_POLICY_STUDY.md). In particular, the worst
observed `canary-v8` return was about −32.3%, so a −40% stop would **not** have
triggered on any of those four observed losses; it exists to cap a genuinely
catastrophic fresh mark when a live exit can still act, not to turn those
ordinary losses into wins. The +50% entry cap is an asymmetric sanity guard on
the live route price relative to the signal print; it sits inside the
pre-existing 3× symmetric gap guard and does not change paper/replay entries.
Both controls are frozen into the live strategy fingerprint and must not be
retuned on this sample.

## 2. Frozen rule

| item | value |
|---|---|
| preset | `--preset canary-v8-printcap10` |
| app | `stream-migrate-canary-printcap10` |
| run directory | `/home/mdev/Programming/signals_trading_v8_printcap10_standalone/output/live/stream_migrate_v8_printcap10_canary02` |
| launcher | `oxfile.canary.printcap10.toml` via `deploy/run_canary_secret.sh` (`LIVE_TRADING_ENABLED=1` only in that app environment) |
| signal / venue | WSOL-quoted pump.fun migration, `quoteInPool >= 30 SOL`, `pool == "pump-amm"` |
| entry window / deadline | first qualifying BUY print within 150 ms |
| first-print gate | floor `>= 0.5 SOL`; cap: abandon the mint when the first qualifying print is `>= 10 SOL` (`first_print_too_large`) |
| entry execution | prepare unsigned route → live guards → sign locally → journal → execute → confirm |
| quote guards | `entry_impact_source=price`, `entry_impact_fallback=false`, symmetric price gap 3×, quote slippage 50..100 bps, impact ceiling 25% pinned but inert under source `price` |
| live entry premium cap | reject a buy quote priced more than **+50%** above the signal print (`entry_quote_premium_cap`), checked before the 3× gap guard |
| exit | exact raw `entry_out_amount` sell at entry + 30 s horizon; fresh mark within 60 s; live retries every 5 s and alerts after 12 attempts |
| live stop-loss | when a fresh mark is `<= entry_px × (1 − 0.40)` before the horizon, latch `stop_loss` (`exit_trigger_ts` / `exit_trigger_reason` persisted) and retry the sale until filled or the position is otherwise blocked; a rebound cannot cancel a failed sale |
| close on stop | on, 30 s shutdown close deadline; unsold positions persist for restart |
| ATA rent reclaim | on after a full exit |
| stake / concurrency | `0.1 SOL` notional, `max_open=1` |
| caps | live max notional `0.1 SOL`, reserve `0.05 SOL`, daily realised loss cap `0.15 SOL`, wallet drift `0.05 SOL`, reconcile every `300 s` |
| fee ceiling | `0.0025 SOL` per trade (priority + Jito tip + network fee) |
| launch fees | priority `2000` lamports, Jito tip `10000` lamports, explicitly supplied by the launcher and frozen in the run fingerprint |
| paper / replay | unchanged: both new live controls are off unless explicitly configured in live mode |
| sample window | 30 closed live trades or 3 days, whichever comes first |

The preset inherits every other pinned `canary-v8` value unchanged. The full
source of truth is `CANARY_V8_PRINTCAP10` in
`signals_trading_v8_printcap10_standalone/src/stream_lane/constants.py`; tests
pin both the whole `canary-v8` fingerprint and the four `canary-v8-printcap10`
overrides.

### Frozen deltas from frozen `canary-v8`

| field | `canary-v8` (frozen) | `canary-v8-printcap10` (new) |
|---|---|---|
| `max_first_print_sol` | `0.0` (no cap) | `10.0` |
| `live_reclaim_ata_rent` | `false` | `true` |
| `live_stop_loss_pct` | `0.0` (off) | `0.40` |
| `live_max_entry_premium_pct` | `0.0` (off) | `0.50` |

Everything else is inherited: `mode=live`, `horizon_s=30`, `max_open=1`,
`notional_sol=0.1`, `starting_sol=0.4`, `fee=0.0125`,
`min_first_print_sol=0.5`, `entry_deadline_ms=150`,
`entry_impact_source="price"`, `entry_impact_fallback=false`,
`max_entry_price_gap=3.0`, `live_max_notional_sol=0.1`,
`live_min_sol_reserve=0.05`, `live_max_daily_loss_sol=0.15`,
`live_max_fee_sol=0.0025`, `live_close_retry_s=5.0`,
`live_close_on_stop=true`, `live_stop_close_s=30.0`,
`live_wallet_drift_sol=0.05`, `live_reconcile_interval_s=300.0`.

### Stop-loss semantics (exact)

- Live only; paper and replay follow the frozen horizon exit.
- Reads `last_px` and `last_ts` from feed trade prints. A mark must be no older
  than `freshness_ms` (`60 s`); staleness is checked against the live tick
  clock and a stale mark cannot trigger.
- Trigger is inclusive at `last_px <= entry_px × (1 − 0.40)`.
- On trigger the lane persists `exit_trigger_ts` and
  `exit_trigger_reason="stop_loss"` on the `Position` before scheduling the
  exit. The latch survives a failed sell, a later rebound print, and a process
  restart: startup requeues a latched exit even if the 30 s horizon has not
  elapsed.
- The sale uses the normal live exit path (exact raw balance, `prepare_sell_raw`,
  `_execute_live_prepared`, confirmed-fill accounting). It is not a market
  order bypass and does not change fees, slippage, accounting or reconciliation.
- A stop-loss that cannot land leaves the position on the book with the latch
  and normal retry/alert behavior; unresolved broadcasts still fail closed.

### Entry premium cap semantics (exact)

- Live only; `live_max_entry_premium_pct` is `0.50` in the new preset.
- The guard compares the prepared buy route's price (`price_sol`) with the
  signal print (`entry_px`): a quote priced **more than** `1.50 × entry_px` is
  rejected with skip reason `entry_quote_premium_cap`, before the existing 3×
  price-gap check.
- A route at exactly +50% is allowed; the cap is asymmetric (a cheaper route
  is not rejected by this guard).
- Rejection is definitive: one prepared quote is consumed and no transaction
  is signed or broadcast. Paper/replay ignore the setting even if present in a
  shared `.env`.

## 3. Scope and caveats

- This is a new run directory and a new fingerprint. The frozen `canary-v8`
  preset now also records the two new keys at `0.0`; its existing
  `stream_migrate_v8_printcap10_canary01` state predates those keys, so the
  live fingerprint refuses a silent resume. Do not edit or pool that directory;
  start the new canary directory only after activation approval.
- A passing canary says only that the live execution path behaved within
  tolerances at 0.1 SOL with these controls. Scaling is a separate decision
  with its own pre-registration.
- The `−40%` stop and `+50%` premium cap were selected as conservative live
  safety controls, not as edge parameters. Any change to them after this
  pre-registration, before or after fills, is a new pre-registration.
- The paper lane and this canary cannot run together on this host: both would
  use the `pumpapi` websocket and double Jupiter quote load. Keep the paper
  lane stopped while the canary runs, or stop the canary first.

## 4. Activation gates (all required)

- [ ] This document is committed on `main` **before** the first trade in the
      new run directory.
- [ ] The new preset/fingerprint tests and the full pytest suite pass on the
      deployed code.
- [ ] A dedicated small hot wallet is funded for the canary with enough for
      notional + reserve + fees (about `0.4 SOL` total; the old canary ended
      near `0.334302509 SOL`). Never use the paper wallet or paper `.env`.
- [ ] `SOLANA_RPC_URL` and wallet key are configured in the canary app
      environment; prefer encrypted `SOLANA_PRIVATE_KEY_ENC` with
      `SOLANA_KEY_PASSWORD` from `~/.config/signals_trading/canary.keypass`
      through `deploy/run_canary_secret.sh`.
- [ ] `LIVE_TRADING_ENABLED=1` exists only in the canary app environment
      (`oxfile.canary.printcap10.toml`); the paper `.env` keeps
      `LIVE_TRADING_ENABLED=0`.
- [ ] A separate app and run directory exist:
      `stream-migrate-canary-printcap10` and
      `output/live/stream_migrate_v8_printcap10_canary02`.
- [ ] The paper lane is stopped on this host, and the paper comparator is
      recorded before launch.
- [ ] The operator has explicitly approved a restart, has verified the kill
      switch (`oxmgr stop stream-migrate-canary-printcap10`), and places the
      **first live trade manually**, checking the signature on-chain.
- [ ] A named operator watches the first session.

If any box is false, the canary is **not active**.

## 5. Endpoints and stop rules

Inherit all primary endpoints and stop rules from
[`V8_LIVE_CANARY_PREREGISTRATION.md`](V8_LIVE_CANARY_PREREGISTRATION.md) §5:
≥95% buy/sell confirmation rates (partial fill `<0.95` counts as failed),
executed PnL > 0 and haircut ≥50% of paper on shared mints, `fees_known=true` on
every closed trade, latency p90 `order → confirmed` ≤500 ms and no single
entry above 1 s, zero unresolved broadcasts/unsellable positions/wallet-state
mismatches. Stop immediately (keep sample unpooled) on any double spend, an
unsellable position after bounded retries, a wallet/state mismatch above
0.05 SOL, any unresolved `unknown` intent, the 0.15 SOL daily realised loss cap
(blocks new entries for the rest of the UTC day; open positions still exit),
or the 15-closed-trade gate (`executed PnL < 0` or haircut `< 50%`).

Additional stop conditions for this pre-registration:

- stop if the canary is ever started with a strategy/fingerprint different from
  the frozen preset (the lane refuses the resume; do not bypass with
  `--allow-legacy-state` on a live canary);
- stop if the paper lane is found running simultaneously on this host;
- stop if a latched stop-loss remains unsold after the bounded retries/alert
  and needs operator reconciliation.

At 30 closed trades, pass only if the inherited criteria hold; otherwise fail
and do not extend or reinterpret the sample.

## 6. Never pooled

The canary is its own app, own run directory and own line in every report. It
is never merged with `canary01`, paper v8-printcap10, v8-nocap, directentry,
frozen v4 or any archive study. A passing canary never authorises live scaling
on its own.

## 7. Launch configuration

```bash
# DO NOT run until all activation gates are checked and the operator approves.
oxmgr validate oxfile.canary.printcap10.toml
oxmgr apply oxfile.canary.printcap10.toml
oxmgr status stream-migrate-canary-printcap10
```

`oxfile.canary.printcap10.toml` carries the explicit priority fee
(`2000` lamports), explicit Jito tip (`10000` lamports), `--mode live
--execute`, `--preset canary-v8-printcap10`, the new run directory, and
`LIVE_TRADING_ENABLED=1` in the app environment. The preset itself refuses to
start unless both fee flags are supplied; the effective fee values are frozen
in the run fingerprint, and a restart with different fees is refused. The
original `oxfile.canary.toml` remains the frozen `canary-v8` definition and is
not a route to starting this canary.

Code reference: `CANARY_V8_PRINTCAP10` in
`src/stream_lane/constants.py`, the live risk paths in `src/stream_lane/live.py`
and `src/stream_lane/engine.py`, fingerprint/summary in
`src/stream_lane/persistence.py`, and validation in `src/stream_migrate_lane.py`.
